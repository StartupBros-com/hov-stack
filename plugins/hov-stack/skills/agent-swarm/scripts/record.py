#!/usr/bin/env python3
"""Keep a campaign's record under git and on the GitHub remote of the repo it serves.

A campaign root is its own git checkout, on the branch campaign/<name> of the repo's
remote. Small files (board, result lines, notes, proposals, the scorer, each line's
source and candidates) are committed and pushed. Environments, large data and build
output stay on the machine that made them and are listed under off-git/, so a second
machine can see what it would have to copy.

  record.py open <root> [--repo <checkout>] [--name <name>]
      Make <root> a record checkout. When campaign/<name> already exists on the
      remote and <root> is empty or missing, this clones it: that is how a second
      machine or agent platform joins a campaign. Run on a plain `git clone` of a
      campaign branch, it finishes the set-up. Without --repo the record is kept
      in git on this machine only. A new record gets a README and a copy of this
      script, so it can be worked from a machine that has neither.
  record.py sync <root> [-m <message>] [--plan]
      Commit what changed, merge what other writers pushed, push. Safe to run
      while workers are still writing files. --plan prints what the sync would
      send and keep back, and commits and pushes nothing. It ends by naming what
      BOARD.md leaves unsaid: a missing `public:` line (the best result anyone can
      download) or `held:` line (each better result that is not filed), and each
      hold that quotes neither a rule with its link nor the operator's dated words
      against filing it.
  record.py held <root> <name> [<name> ...]
      May a job that files by itself send this entry? Exits 0 when nothing BOARD.md says
      is held names it, with or without its file extension. Exits 1 when something does or
      everything is held, and when BOARD.md cannot be read or has no `held:` line: file
      only on 0. It knows an entry by the names it is given, so give every name the board
      may use (its file, its score, "entry 7"), and give its file a name of its own: one
      called upload.zip stops when a hold says "upload". Run it right before the upload,
      so that ruling an entry out on the board stops a job set up days earlier.
  record.py list <checkout>
      Print the campaigns that exist on the checkout's remote.
  record.py try <root> <candidate> [--line <name>] [--parent <id>] [--scorer <name>]
      Score one candidate with the scorer the record declares in frozen/scorer.json
      and append the result to tries.jsonl. The try's id is the hash of the
      candidate's content, so the same candidate under the same scorer is recorded
      once, on any machine. A scorer that fails or runs out of time leaves a line
      with no score, never a zero. A try whose scorer ran out of time or could not
      start is scored again the next time the same candidate is tried; any other
      result is final. --none records a run that produced no candidate.
      Works in a plain folder too: a worker's own copy of a record need not be a
      git checkout.
      cases.jsonl in the record names answers the scorer must get right, one line each:
        {"file": "cases/good.txt", "score": 164}
        {"file": "cases/bad.txt", "score": null, "why": "three points on one line"}
      A number is the exact score the file must get; null says it must be refused. Each
      runs once per scorer and machine, before the first try. When one comes out wrong,
      `try` scores nothing until the scorer (or the case) is mended. "scorer": "<name>"
      keeps a case to one declared scorer. A wrong answer that ever got through is
      worth a line.
  record.py tries <root> [--line <name>] [--top <n>] [--json]
      Rank the tries that `try` recorded, best first, per scorer. Lines written any
      other way are counted and left out.

A record holds the brief, notes and tries, so open and sync send it only to a remote
confirmed private: a github.com repository GitHub says is private, or a path on this
machine. Any other host is refused unless CAMPAIGN_RECORD_REMOTE_PRIVATE=1 says
someone has confirmed it is private.

Exit status: 0 done, 1 usage or git error (nothing was committed), 2 this machine
and another writer hold different versions of the same path (nothing was pushed
and no file was touched), 3 the remote could not be reached, refused the push or
is not confirmed private (what was committed is kept here).
"""
from __future__ import annotations

import argparse
import decimal
import fcntl
import gzip
import hashlib
import io
import json
import math
import os
import re
import shutil
import signal
import socket
import stat
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import urllib.error
import urllib.request
import zipfile

PREFIX = "campaign/"
MAX_BYTES = int(os.environ.get("CAMPAIGN_RECORD_MAX_BYTES", "50000000"))
MAX_COMMIT_BYTES = int(os.environ.get("CAMPAIGN_RECORD_MAX_COMMIT_BYTES", "1500000000"))
# What the secret check reads inside archives on one sync, summed over every archive it opens.
# It reads about 12 MB a second, so this bounds the check at a few minutes.
ARCHIVE_SCAN_BYTES = int(os.environ.get("CAMPAIGN_RECORD_ARCHIVE_SCAN_BYTES", "2000000000"))
ARCHIVE_DEPTH = 2  # an archive and the archives inside it, the depth gitleaks was run with
NESTED_ZIP_MAX = 64 << 20  # a zip inside an archive is read into memory to be opened
SCAN_CHUNK = 4 << 20
SCAN_OVERLAP = 64 << 10  # a token cut by a chunk edge is seen whole in the next chunk
PUSH_ATTEMPTS = 5
LOCK_WAIT_SECONDS = 300
PLACEHOLDER_EMAIL = "campaign-record@users.noreply.github.com"
# The campaign's memory. Never kept out for size: a record without them is no record.
MEMORY_FILES = ("BOARD.md", "brief.md", "tries.jsonl", "cases.jsonl", "notes.md")

GITIGNORE = """\
# Environments, caches, build output and credential files stay on the machine that
# made them. record.py lists them under off-git/. Data files are decided by size,
# not by name, so a small candidate is always recorded. Add a line here for anything
# else this campaign should keep out of git.
.venv/
venv/
node_modules
__pycache__/
*.py[cod]
.cache/
uv-cache/
.pytest_cache/
.mypy_cache/
.ruff_cache/
*.egg-info/
.pnpm-store/
.next/
.turbo/
dist/
build/
*.o
*.a
*.so
*.dylib
*.swp
.DS_Store
.env
.env.*
.secrets
*.pem
*.key
"""

KEEP = """
# The record's own files are always recorded, whatever the lines above say.
!/BOARD.md
!/brief.md
!/tries.jsonl
!/cases.jsonl
!/notes.md
!/README.md
!/record.py
!/.gitignore
!/.gitattributes
"""

GITATTRIBUTES = """\
# Two writers appending to these files both keep their lines.
/tries.jsonl merge=union
/cases.jsonl merge=union
/notes.md merge=union
"""

README = """\
# @BRANCH@

The working record of a search campaign: an attempt to beat the best known result on one
scored goal. `BOARD.md` is its state on one screen (the target, our best, the lines being
tried, the dead ends). `brief.md` states the goal and the scorer. `tries.jsonl` has one line
per scored try, `notes.md` holds what workers learned, `frozen/` holds the scorer and
`tries/<line>/` holds each line's work. `off-git/` lists the files each machine keeps out of
git (environments, large data, build output), with size and checksum.

This branch never merges into main. A result reaches main through a normal pull request.

## Working on it from another machine or agent platform

@CLONE@
    python3 <folder>/record.py open <folder>
    ... work ...
    python3 <folder>/record.py sync <folder> -m "<what you did>"

- The board has one writer: the lead named on its record line. Everyone else adds and leaves
  what is there as it is: result lines appended to `tries.jsonl`, notes appended to `notes.md`,
  proposals as new files under `proposals/`, work in a `tries/<line>/` folder of your own.
- Score with the copy in `frozen/`. A number is a score when that copy printed it. When
  `frozen/scorer.json` declares the scorer, let the record run it:
  `python3 <folder>/record.py try <folder> <candidate> --line <name>` scores the candidate,
  keeps a copy of it under `tries/<name>/` and writes the result line itself, and
  `python3 <folder>/record.py tries <folder>` lists what has been tried, best first.
  `cases.jsonl` names answers the scorer must get right (`record.py --help` shows a line):
  `try` scores nothing while one comes out wrong. Without
  a declared scorer, or for a result that is not one number for one candidate, use the
  command `brief.md` gives and append the line yourself.
- `sync` commits, merges what other writers pushed, and pushes. It names anything it left out
  of the record. Exit status 2 means you and another writer changed the same lines of one
  file: nothing is lost, and the message says how to settle it.
- A file listed under `off-git/` lives only on the machine its listing names. Copy it from
  there (`scp`, `rsync`) when your work needs it. Each listing names its machine and folder
  for that reason. Empty folders, pipes and sockets are not recorded, and archives over the
  size limit are not opened by the secret check.
- Claim a line in `notes.md` and sync before you start on it, so two machines do not work
  the same one.
- This branch lives in the code repo, so that repo's ordinary `git fetch` downloads it too.
  A checkout that should skip the records can run
  `git config --add remote.origin.fetch '^refs/heads/campaign/*'`.
"""

SCRIPT_MARKER = "Keep a campaign's record under git"

BINARY_MAGIC = (
    b"\x7fELF",
    b"\xfe\xed\xfa\xce",
    b"\xfe\xed\xfa\xcf",
    b"\xce\xfa\xed\xfe",
    b"\xcf\xfa\xed\xfe",
    b"\xca\xfe\xba\xbe",
)

# The secret check every sync runs, inside archives too. It is the whole check unless
# CAMPAIGN_RECORD_SCANNER=auto adds gitleaks beside it; =off turns both off. gitleaks is
# opt-in: its memory grows with the longest line it reads, so a record holding large
# one-line data files can run a machine out of memory.
SECRET_PATTERNS = [
    ("private-key", re.compile(rb"-----BEGIN [A-Z ]*PRIVATE KEY(?: BLOCK)?-----")),
    ("github-token", re.compile(rb"\b(?:gh[pousr]_[A-Za-z0-9]{36,}|github_pat_[A-Za-z0-9_]{40,})")),
    ("anthropic-key", re.compile(rb"\bsk-ant-[A-Za-z0-9_-]{20,}")),
    ("openai-key", re.compile(rb"\bsk-(?:proj-)?[A-Za-z0-9_-]{40,}")),
    ("aws-access-key", re.compile(rb"\bAKIA[0-9A-Z]{16}\b")),
    ("slack-token", re.compile(rb"\bxox[baprs]-[A-Za-z0-9-]{10,}")),
    ("stripe-key", re.compile(rb"\b(?:[sr]k_(?:live|test)_|whsec_)[A-Za-z0-9]{20,}")),
    ("google-api-key", re.compile(rb"\bAIza[0-9A-Za-z_-]{35}\b")),
    ("google-oauth-token", re.compile(rb"\bya29\.[A-Za-z0-9_-]{20,}")),
    ("url-password", re.compile(rb"\b[a-z][a-z0-9+.-]{1,20}://[^\s/:@'\"<>]{1,64}:[^\s/@'\"<>]{3,}@[A-Za-z0-9.-]+")),
    ("bearer-token", re.compile(rb"\b(?i:authorization[\"']?\s*[:=]\s*[\"']?bearer)\s+[A-Za-z0-9._~+/=-]{20,}")),
    ("jwt", re.compile(rb"\beyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}")),
    ("supabase-token", re.compile(rb"\b(?:sbp|sb_secret)_[A-Za-z0-9_-]{30,}")),
    ("resend-key", re.compile(rb"\bre_[A-Za-z0-9]{8,}_[A-Za-z0-9]{16,}")),
    ("huggingface-token", re.compile(rb"\bhf_[A-Za-z0-9]{30,}")),
    ("sendgrid-key", re.compile(rb"\bSG\.[A-Za-z0-9_-]{16,}\.[A-Za-z0-9_-]{16,}")),
    ("posthog-personal-key", re.compile(rb"\bphx_[A-Za-z0-9]{30,}")),
    ("npm-token", re.compile(rb"\bnpm_[A-Za-z0-9]{36}\b|_authToken\s*=\s*\S{8,}")),
    ("fal-key", re.compile(rb"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}:[0-9a-f]{32}\b")),
]
# An encoded separator (a literal \n, \u000a, %0A, a colour code) ends in a word character,
# so \b sees no edge between it and the token it precedes. One more rule reads the same
# shapes straight after one; giving each rule both starts made a scan six times slower.
SECRET_PATTERNS.append(("escaped-token", re.compile(
    rb"(?:\\(?:[bfnrtv0]|u[0-9a-fA-F]{4}|x[0-9a-fA-F]{2})|%[0-7][0-9a-fA-F]|\[[0-9;]*m)(?:"
    + b"|".join(b"(?:" + p.pattern[2:] + b")" for _rule, p in SECRET_PATTERNS if p.pattern.startswith(rb"\b")) + b")")))

# Files that hold credentials by convention. Kept on the machine whatever they contain.
CREDENTIAL_NAME = re.compile(
    r"(?:^|/)(?:[._]netrc|\.git-credentials|\.npmrc|\.pypirc|\.pgpass|\.htpasswd|\.arena-credentials|\.secrets"
    r"|credentials\.json|kubeconfig|id_(?:rsa|dsa|ecdsa|ed25519)[^/]*|[^/]*\.(?:p12|pfx|kdbx|jks|keystore)"
    r"|cookies?(?:\.txt|\.sqlite|\.jar)?|[^/]*cookie-?jar[^/]*)$"
    r"|(?:^|/)\.aws/credentials$|(?:^|/)\.docker/config\.json$|(?:^|/)\.kube/config$",
    re.IGNORECASE,
)

GITLEAKS_CONFIG = "[extend]\nuseDefault = true\n"


class RecordError(Exception):
    """A failure the caller can act on; carries the exit status."""

    def __init__(self, message: str, status: int = 1):
        super().__init__(message)
        self.status = status


class CaseError(RecordError):
    """The scorer is wrong on a known answer, or a known answer cannot be used. It says nothing about a candidate."""


class LockHeld(RecordError):
    """The record's lock was not free within the wait. Nothing was written: the same call works once it is."""


def run(argv, cwd=None, data=None, timeout=600, env=None):
    return subprocess.run(argv, cwd=cwd, input=data, capture_output=True, timeout=timeout, env=env)


def scrub(detail: str) -> str:
    """Drop a user:password part from any URL in text that is about to be printed."""
    return re.sub(r"://[^/\s@:]+:[^/\s@]+@", "://", detail)


def clean_url(url):
    """The remote's URL without a password, for the README, the banner and messages."""
    if not url:
        return url
    url = re.sub(r"^(https?://)[^/@]*@", r"\1", url)
    return re.sub(r"^([a-z][a-z0-9+.-]*://[^/@:]*):[^/@]*@", r"\1@", url)


def said(proc) -> str:
    return scrub((proc.stderr.decode("utf-8", "replace") + proc.stdout.decode("utf-8", "replace")).strip())


def git(root, *args, check=True, data=None, timeout=600, env=None):
    proc = run(["git", "-C", root, *args], data=data, timeout=timeout, env=env)
    if check and proc.returncode != 0:
        raise RecordError("git %s failed in %s:\n%s" % (" ".join(args[:2]), root, said(proc)))
    return proc


def git_dir(root: str) -> str:
    """The checkout's git folder, which is not <root>/.git when .git is a file."""
    return text(git(root, "rev-parse", "--absolute-git-dir"))


def text(proc) -> str:
    return proc.stdout.decode("utf-8", "replace").strip()


def nul_list(proc) -> list[str]:
    return [p.decode("utf-8", "surrogateescape") for p in proc.stdout.split(b"\0") if p]


def human(count: int) -> str:
    for unit, size in (("GB", 1 << 30), ("MB", 1 << 20), ("KB", 1 << 10)):
        if count >= size:
            return "%.1f %s" % (count / size, unit)
    return "%d B" % count


def is_record_top(root: str) -> bool:
    if not os.path.exists(os.path.join(root, ".git")):
        return False
    proc = git(root, "rev-parse", "--show-toplevel", check=False)
    return proc.returncode == 0 and os.path.realpath(text(proc)) == os.path.realpath(root)


def enclosing_checkout(path: str):
    probe = path
    while probe and not os.path.isdir(probe):
        parent = os.path.dirname(probe)
        if parent == probe:
            return None
        probe = parent
    proc = git(probe, "rev-parse", "--show-toplevel", check=False)
    return text(proc) if proc.returncode == 0 else None


def has_head(root: str) -> bool:
    return git(root, "rev-parse", "--verify", "-q", "HEAD", check=False).returncode == 0


def current_branch(root: str) -> str:
    proc = git(root, "symbolic-ref", "--short", "-q", "HEAD", check=False)
    if proc.returncode != 0:
        raise RecordError(
            "%s is not on a branch (a commit was checked out directly). Nothing was committed. Go back to the "
            "campaign's branch with: git -C %s checkout %s<name>" % (root, root, PREFIX))
    return text(proc)


def origin_url(root: str):
    proc = git(root, "remote", "get-url", "origin", check=False)
    return text(proc) if proc.returncode == 0 else None


def push_url(root: str):
    """Where `git push origin` sends commits: a pushurl or insteadOf rule can differ from the fetch URL."""
    proc = git(root, "remote", "get-url", "--push", "origin", check=False)
    return text(proc) if proc.returncode == 0 else None


GITHUB_REMOTE = re.compile(
    r"^(?:https?://(?:[^@/]+@)?github\.com/|ssh://git@github\.com/|git@github\.com:)([^/\s]+)/([^/\s]+?)(?:\.git)?/?$")


def on_this_machine(url: str) -> bool:
    """A path or file:// URL: pushing there publishes nothing."""
    return url.startswith("file://") or ("://" not in url and not re.match(r"[^/]*:", url))


def anonymous_lookup(slug: str):
    """GitHub's answer to a caller who is not signed in: 200 for a public repository, 404 for a private one."""
    api = os.environ.get("CAMPAIGN_RECORD_GITHUB_API", "https://api.github.com")
    request = urllib.request.Request("%s/repos/%s" % (api, slug), headers={"User-Agent": "campaign-record"})
    try:
        with urllib.request.urlopen(request, timeout=30) as reply:
            return reply.status
    except urllib.error.HTTPError as error:
        return error.code
    except (urllib.error.URLError, OSError, ValueError):
        return None


def publishes(url: str):
    """Why pushing a record to url could make it public, or None when the remote is confirmed private."""
    if os.environ.get("CAMPAIGN_RECORD_REMOTE_PRIVATE") == "1" or on_this_machine(url):
        return None
    match = GITHUB_REMOTE.match(url)
    if not match:
        return ("%s is not a github.com repository, so this script cannot tell whether it is private. Set "
                "CAMPAIGN_RECORD_REMOTE_PRIVATE=1 once you have confirmed it is." % clean_url(url))
    slug = "%s/%s" % match.groups()
    public = ("%s is a public repository: pushing the record there would publish the brief, notes and tries. "
              "Keep this campaign's record on a private repository's remote." % slug)
    gh = shutil.which("gh")
    if gh:
        proc = run([gh, "api", "repos/" + slug, "--jq", ".private"], timeout=60)
        answer = text(proc) if proc.returncode == 0 else ""
        if answer == "true":
            return None
        if answer == "false":
            return public
    code = anonymous_lookup(slug)
    if code == 404:
        return None
    if code == 200:
        return public
    return "could not confirm %s is private (GitHub answered %s); try again when it answers." % (slug, code or "nothing")


def web_url(url, branch):
    if not url:
        return None
    match = re.search(r"github\.com[:/]([^/]+)/([^/]+?)(?:\.git)?/?$", url)
    return "https://github.com/%s/%s/tree/%s" % (match.group(1), match.group(2), branch) if match else None


def remote_head(url: str, branch: str, status: int = 1) -> str:
    """The branch's commit on the remote, or "" when the remote has no such branch."""
    proc = run(["git", "ls-remote", "--heads", url, "refs/heads/" + branch], timeout=120)
    if proc.returncode != 0:
        raise RecordError("could not reach %s:\n%s" % (clean_url(url), said(proc)), status)
    return proc.stdout.decode().split("\t", 1)[0].strip()


def remote_campaigns(url: str) -> list[tuple[str, str]]:
    """(name, commit) of every campaign branch on the remote."""
    proc = run(["git", "ls-remote", "--heads", url, "refs/heads/%s*" % PREFIX], timeout=120)
    if proc.returncode != 0:
        raise RecordError("could not reach %s:\n%s" % (clean_url(url), said(proc)))
    rows = [line.split("\t", 1) for line in proc.stdout.decode().splitlines() if "\t" in line]
    return sorted((ref[len("refs/heads/" + PREFIX):], sha) for sha, ref in rows)


def support_files(root: str, repo=None) -> None:
    """Write the record's ignore and merge rules when the folder has none."""
    ignore = os.path.join(root, ".gitignore")
    if not os.path.lexists(ignore):
        body = GITIGNORE
        if repo:
            try:
                with open(os.path.join(repo, ".gitignore"), encoding="utf-8", errors="replace") as handle:
                    inherited = handle.read().strip()
            except OSError:
                inherited = ""
            if inherited:
                body += "\n# What %s itself keeps out of git:\n%s\n" % (os.path.basename(repo.rstrip("/")), inherited)
                body += KEEP
        with open(ignore, "w", encoding="utf-8") as handle:
            handle.write(body)
    attributes = os.path.join(root, ".gitattributes")
    if not os.path.lexists(attributes):
        with open(attributes, "w", encoding="utf-8") as handle:
            handle.write(GITATTRIBUTES)
    if os.path.exists(os.path.join(root, CASE_FILE)):  # a record opened before there was such a file
        if git(root, "check-ignore", "-q", CASE_FILE, check=False).returncode == 0:
            add_rule(ignore, "!/" + CASE_FILE)
        if "unspecified" in text(git(root, "check-attr", "merge", CASE_FILE)):
            add_rule(attributes, "/%s merge=union" % CASE_FILE)


def add_rule(path: str, rule: str) -> None:
    with open(path, "a+", encoding="utf-8", errors="surrogateescape") as handle:
        handle.seek(0)
        held = handle.read()
        if rule in held.splitlines():
            return  # there already, and git does not act on it: a file that is a link, say
        handle.write(("" if not held or held.endswith("\n") else "\n") + rule + "\n")


def write_guide(root: str, branch: str, url) -> None:
    """Make the record usable where this skill is not installed: a README and this script."""
    readme = os.path.join(root, "README.md")
    url = clean_url(url)
    if not os.path.lexists(readme):
        clone = ("    git clone --single-branch --branch %s %s <folder>" % (branch, url) if url
                 else "    (this record has no remote yet: it is kept on %s only)" % socket.gethostname())
        with open(readme, "w", encoding="utf-8") as handle:
            handle.write(README.replace("@BRANCH@", branch).replace("@CLONE@", clone))
    source, target = os.path.abspath(__file__), os.path.join(root, "record.py")
    if os.path.realpath(source) == os.path.realpath(target):
        return
    if os.path.lexists(target):
        try:
            with open(target, encoding="utf-8", errors="replace") as handle:
                if SCRIPT_MARKER not in handle.read(400):
                    return  # the campaign has a record.py of its own; leave it
        except OSError:
            return
    shutil.copyfile(source, target)


def renew_script(root: str) -> None:
    """Replace the record's own copy of this script when it is one that would pass over cases.jsonl.

    Only that one: machines hold different versions, and replacing any other would have them take turns.
    """
    target = os.path.join(root, "record.py")
    try:
        with open(target, encoding="utf-8", errors="replace") as handle:
            held = handle.read()
        if SCRIPT_MARKER not in held[:400] or CASE_FILE in held or not os.path.exists(os.path.join(root, CASE_FILE)):
            return
        scratch = "%s.part-%d-%s" % (target, os.getpid(), os.urandom(4).hex())
        shutil.copyfile(os.path.abspath(__file__), scratch)
        os.replace(scratch, target)
    except OSError:
        pass  # no copy here, or not ours to change


def set_identity(root: str) -> None:
    """Commit as the GitHub account's no-reply address, set in this checkout only.

    GitHub refuses a push whose commits carry an address the account keeps private,
    and a record that cannot be pushed is the failure this script exists to prevent.
    """
    email = os.environ.get("CAMPAIGN_RECORD_EMAIL")
    name = os.environ.get("CAMPAIGN_RECORD_NAME")
    if not email and shutil.which("gh"):
        try:
            proc = run(
                ["gh", "api", "user", "--jq", r'(.id|tostring) + "+" + .login + "@users.noreply.github.com\t" + .login'],
                timeout=30,
            )
        except (OSError, subprocess.TimeoutExpired):
            proc = None
        if proc is not None and proc.returncode == 0 and b"\t" in proc.stdout:
            email, login = proc.stdout.decode().strip().split("\t", 1)
            name = name or login
    if email:
        git(root, "config", "--local", "user.email", email)
    if name:
        git(root, "config", "--local", "user.name", name)


def local_config(root: str, key: str) -> str:
    return text(git(root, "config", "--local", "--get", key, check=False))


def identity_env(root: str) -> dict:
    """The environment for a commit: this checkout's own identity and nothing inherited.

    The machine's global identity is never used. It may carry an address the account
    keeps private, which would publish it and make GitHub refuse the push.
    """
    if not local_config(root, "user.email"):
        set_identity(root)
    if not local_config(root, "user.email"):
        git(root, "config", "--local", "user.email", PLACEHOLDER_EMAIL)
        print("record: no GitHub login found on this machine (gh), so commits carry %s. Set "
              "CAMPAIGN_RECORD_EMAIL to the account's no-reply address to sign them as you." % PLACEHOLDER_EMAIL,
              file=sys.stderr)
    if not local_config(root, "user.name"):
        git(root, "config", "--local", "user.name", "campaign record")
    email, name = local_config(root, "user.email"), local_config(root, "user.name")
    env = dict(os.environ)
    env.update(GIT_AUTHOR_EMAIL=email, GIT_COMMITTER_EMAIL=email, GIT_AUTHOR_NAME=name, GIT_COMMITTER_NAME=name)
    return env


def ensure_checkout(root: str) -> None:
    """Per-checkout settings that a clone does not carry. Run by open and by every sync."""
    info = os.path.join(git_dir(root), "info")
    os.makedirs(info, exist_ok=True)
    # The same paths are recorded on every machine: the built-in list always applies, and a
    # machine's own global ignore file (which another machine does not have) never does.
    with open(os.path.join(info, "exclude"), "w", encoding="utf-8") as handle:
        handle.write(GITIGNORE)
    nothing = os.path.join(info, "campaign-record-no-global-ignore")
    with open(nothing, "w", encoding="utf-8"):
        pass
    if local_config(root, "core.excludesFile") != nothing:
        git(root, "config", "--local", "core.excludesFile", nothing)


def frozen_files(root: str):
    for base, _dirs, files in os.walk(os.path.join(root, "frozen")):
        for name in files:
            path = os.path.join(base, name)
            if not os.path.islink(path):
                yield path


def writable_frozen(root: str) -> set:
    """Scorer files whoever owns this folder left writable. A merge leaves them that way."""
    kept = set()
    for path in frozen_files(root):
        try:
            if stat.S_IMODE(os.stat(path).st_mode) & 0o222:
                kept.add(path)
        except OSError:
            pass
    return kept


def protect_frozen(root: str, keep=()) -> None:
    """Git checks files out writable, so the scorer git wrote is made read-only again.

    Called where git wrote the files: a join, the first open of a plain clone, and a merge.
    Files a lead put in the folder keep the mode the lead gave them.
    """
    for path in frozen_files(root):
        if path in keep:
            continue
        try:
            os.chmod(path, stat.S_IMODE(os.stat(path).st_mode) & ~0o222)
        except OSError:
            pass


def cmd_open(args) -> int:
    root = os.path.abspath(args.root)
    repo = os.path.abspath(args.repo) if args.repo else None
    url = None
    if repo:
        url = origin_url(repo)
        if not url:
            raise RecordError("%s has no remote named origin" % args.repo)
        refusal = publishes(url)
        if refusal:
            raise RecordError("nothing was opened: " + refusal)

    if is_record_top(root):
        branch = current_branch(root)
        if not branch.startswith(PREFIX):
            raise RecordError("%s is a git checkout on %s, not a campaign record" % (root, branch))
        if args.name and PREFIX + args.name != branch:
            raise RecordError("%s is already the record of %s, not %s" % (root, branch, PREFIX + args.name))
        if url and not origin_url(root):
            git(root, "remote", "add", "origin", url)
        plain_clone = not local_config(root, "campaign.root")  # this script has not seen the folder yet
        ensure_checkout(root)
        support_files(root, repo)
        write_guide(root, branch, origin_url(root))
        set_identity(root)
        listing_path(root)
        if plain_clone:
            protect_frozen(root)
        print("record: %s is open at %s (remote: %s)"
              % (branch, root, clean_url(origin_url(root)) or "none, this machine only"))
        return 0

    name = args.name or os.path.basename(root.rstrip("/"))
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", name) or name.endswith(".lock") or ".." in name:
        raise RecordError("campaign name %r must be letters, digits, dots, dashes or underscores" % name)
    branch = PREFIX + name
    outer = enclosing_checkout(root)
    if outer:
        raise RecordError(
            "%s is inside the checkout %s. A campaign record is its own checkout beside the repo, "
            "so a worktree clean-up can never remove it." % (root, outer)
        )

    holds_files = os.path.isdir(root) and any(os.scandir(root))
    if url and remote_head(url, branch):
        if holds_files:
            raise RecordError(
                "%s already exists on %s and %s already holds files. To join that campaign, open an "
                "empty folder. To publish this folder as a different campaign, pass --name."
                % (branch, clean_url(url), root)
            )
        os.makedirs(os.path.dirname(root), exist_ok=True)
        proc = run(["git", "clone", "-q", "--single-branch", "--branch", branch, url, root], timeout=900)
        if proc.returncode != 0:
            raise RecordError("clone of %s failed:\n%s" % (branch, said(proc)))
        ensure_checkout(root)
        set_identity(root)
        listing_path(root)
        protect_frozen(root)
        print("record: joined %s at %s (%s)" % (branch, root, text(git(root, "log", "-1", "--format=%h %s"))))
        print("  files other machines keep off git are listed under %s" % os.path.join(root, "off-git"))
        return 0

    os.makedirs(root, exist_ok=True)
    proc = run(["git", "init", "-q", "-b", branch, root])
    if proc.returncode != 0:
        raise RecordError("git init failed:\n%s" % proc.stderr.decode("utf-8", "replace").strip())
    if url:
        git(root, "remote", "add", "origin", url)
    ensure_checkout(root)
    support_files(root, repo)
    write_guide(root, branch, url)
    set_identity(root)
    listing_path(root)
    print("record: opened %s at %s (remote: %s)" % (branch, root, clean_url(url) or "none, this machine only"))
    print("  nothing is pushed until the first sync; `sync %s --plan` shows what it would send" % root)
    others = [other for other, _sha in remote_campaigns(url)] if url else []
    if others:
        print("  this is a NEW campaign. %s already has: %s. To join one of those instead, remove %s and run "
              "open on an empty folder with --name <that name>."
              % (clean_url(url), ", ".join(others), os.path.join(root, ".git")))
    return 0


def file_sha256(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


class HashCache:
    """sha256 of large files, kept in .git so an unchanged file is hashed once."""

    def __init__(self, root: str):
        self.path = os.path.join(git_dir(root), "campaign-record-hashes.json")
        try:
            with open(self.path, encoding="utf-8") as handle:
                data = json.load(handle)
        except (OSError, ValueError):
            data = {}
        self.data = data if isinstance(data, dict) else {}
        self.seen = {}

    def digest(self, root: str, rel: str) -> str:
        full = os.path.join(root, rel)
        try:
            info = os.stat(full)
            key = [info.st_size, info.st_mtime_ns]
            cached = self.seen.get(rel) or self.data.get(rel)
            known = isinstance(cached, list) and len(cached) == 3 and cached[:2] == key and isinstance(cached[2], str)
            value = cached[2] if known else file_sha256(full)
        except OSError:
            return "-"
        self.seen[rel] = key + [value]
        return value

    def save(self) -> None:
        with open(self.path, "w", encoding="utf-8") as handle:
            json.dump(self.seen, handle)


def looks_built(path: str) -> bool:
    try:
        with open(path, "rb") as handle:
            return handle.read(4) in BINARY_MAGIC
    except OSError:
        return False


def link_stays_inside(root: str, full: str) -> bool:
    """A relative link to something inside the campaign folder means the same on any machine."""
    if os.path.isabs(os.readlink(full)):
        return False
    top, target = os.path.realpath(root), os.path.realpath(full)
    return target == top or target.startswith(top + os.sep)


def is_tracked(root: str, rel: str) -> bool:
    return git(root, "--literal-pathspecs", "ls-files", "--error-unmatch", "--", rel, check=False).returncode == 0


def classify(root: str):
    """Split what changed into paths to stage and paths that stay off git, with the reason.

    Also returns the folders git could not read, which would otherwise go missing unnoticed.
    """
    listed = git(root, "ls-files", "-z", "--others", "--exclude-standard")
    unreadable = re.findall(r"could not open directory '([^']*)'", listed.stderr.decode("utf-8", "replace"))
    untracked = [rel for rel in nul_list(listed) if not (SCRATCH_COPY.match(rel) or LOCK_LEFT.match(rel))]
    changed = nul_list(git(root, "ls-files", "-z", "--modified"))
    stage, off = [], []
    for rel in sorted(set(untracked + changed)):
        full = os.path.join(root, rel)
        if rel.startswith("off-git/"):
            continue
        if rel.endswith("/"):
            off.append(("nested-checkout", rel))
        elif not os.path.lexists(full):
            stage.append(rel)
        elif CREDENTIAL_NAME.search(rel):
            off.append(("credential-file", rel))
        elif os.path.islink(full):
            if link_stays_inside(root, full):
                stage.append(rel)
            else:
                off.append(("link", rel))
        elif not os.path.isfile(full):
            continue
        elif rel not in MEMORY_FILES and os.path.getsize(full) > MAX_BYTES:
            off.append(("size", rel))
        elif looks_built(full):
            off.append(("build-output", rel))
        else:
            stage.append(rel)
    ignored = nul_list(git(root, "ls-files", "-z", "--others", "--ignored", "--exclude-standard", "--directory"))
    off.extend(("ignored", rel) for rel in ignored if not rel.startswith("off-git/"))
    return stage, off, sorted(set(unreadable))


def listing_path(root: str) -> str:
    """This checkout's own listing file, so two checkouts never write the same one.

    Named for the host and the folder, and worked out again on every run: a folder that
    was copied to another place or machine carries the first one's git config with it.
    """
    host = re.sub(r"[^A-Za-z0-9._-]", "-", socket.gethostname()) or "host"
    real = os.path.realpath(root)
    want = "off-git/%s-%s.tsv" % (host, hashlib.sha256(real.encode("utf-8", "surrogateescape")).hexdigest()[:6])
    have, was = local_config(root, "campaign.listing"), local_config(root, "campaign.root")
    if have != want or was != real:
        if have and have != want and was and not os.path.isdir(was):
            # The folder was moved, not copied: the old listing describes this same folder.
            stale = os.path.join(root, have)
            if os.path.isfile(stale):
                os.remove(stale)
        git(root, "config", "--local", "campaign.listing", want)
        git(root, "config", "--local", "campaign.root", real)
    return want


def mask(path: str) -> str:
    """A path as it may be printed or pushed: anything shaped like a credential is cut out."""
    raw = path.encode("utf-8", "surrogateescape")
    for _rule, pattern in SECRET_PATTERNS:
        raw = pattern.sub(b"[masked]", raw)
    return raw.decode("utf-8", "surrogateescape")


def off_rows(root: str, off, cache: HashCache):
    rows = []
    for reason, path in sorted(set(off), key=lambda item: (item[1], item[0])):
        target = os.path.join(root, path)
        size, digest = None, "-"
        if os.path.isfile(target) and not os.path.islink(target):
            try:
                size = os.path.getsize(target)
            except OSError:
                size = None
            if size is not None and size > MAX_BYTES:
                digest = cache.digest(root, path)
        rows.append((reason, size, digest, path))
    return rows


def write_listing(root: str, rows) -> str:
    rel = listing_path(root)
    full = os.path.join(root, rel)
    if not rows:
        if os.path.exists(full):
            os.remove(full)
        return rel
    os.makedirs(os.path.dirname(full), exist_ok=True)
    lines = [
        "# Files in this campaign folder that are not in git, on host %s under %s." % (socket.gethostname(), root),
        "# Reasons: size (over %d bytes), build-output, ignored (.gitignore), link (points outside the" % MAX_BYTES,
        "# folder), nested-checkout (has its own git), credential-file (kept out by its name),",
        "# possible-secret (held back by the secret check).",
        "# reason\tbytes\tsha256\tpath",
    ]
    for reason, size, digest, path in rows:
        shown = mask(path).replace("\t", "?").replace("\n", "?")
        lines.append("\t".join((reason, "-" if size is None else str(size), digest, shown)))
    with open(full, "w", encoding="utf-8", errors="surrogateescape") as handle:
        handle.write("\n".join(lines) + "\n")
    return rel


def add_paths(root: str, paths) -> list[str]:
    """Stage the paths and return the ones that could not be read this time.

    A worker may delete or rewrite a file between the listing and the add, so a path
    that is gone and was never tracked is dropped, and one git cannot read is left for
    the next sync, instead of failing the whole sync.
    """
    paths = [p for p in paths if os.path.lexists(os.path.join(root, p)) or is_tracked(root, p)]
    if not paths:
        return []
    payload = b"\0".join(p.encode("utf-8", "surrogateescape") for p in paths) + b"\0"
    proc = git(root, "--literal-pathspecs", "add", "--pathspec-from-file=-", "--pathspec-file-nul",
               data=payload, check=False)
    if proc.returncode == 0:
        return []
    skipped = []
    for rel in paths:
        if not (os.path.lexists(os.path.join(root, rel)) or is_tracked(root, rel)):
            continue
        one = git(root, "--literal-pathspecs", "add", "--", rel, check=False)
        if one.returncode == 0:
            continue
        detail = said(one)
        if "index.lock" in detail or "Unable to create" in detail or "unable to write" in detail.lower():
            raise RecordError(
                "nothing was committed or pushed: git could not write its index in %s.\n%s\nWhen no other git "
                "command is running there, remove the left-over index.lock it names and sync again." % (root, detail))
        skipped.append(rel)
    return skipped


def unstage(root: str, paths) -> None:
    for rel in paths:
        if has_head(root) and git(root, "cat-file", "-e", "HEAD:" + rel, check=False).returncode == 0:
            git(root, "--literal-pathspecs", "restore", "--staged", "--", rel)
        else:
            git(root, "--literal-pathspecs", "rm", "-q", "--cached", "--", rel)


def staged(root: str, kinds: str) -> list[str]:
    return nul_list(git(root, "diff", "--cached", "--no-renames", "--name-only", "-z", "--diff-filter=" + kinds))


def reset_index(root: str) -> None:
    """Unstage everything without touching a file in the folder."""
    git(root, "read-tree", "HEAD" if has_head(root) else "--empty")


def gitleaks_findings(root: str) -> list:
    """Run gitleaks over the staged files with settings the record cannot change.

    The config is this script's, so a .gitleaks.toml in the folder, a GITLEAKS_CONFIG
    variable and an inline allow comment switch nothing off. One thing clears a false
    alarm: its path:rule:line in the record's .gitleaksignore, which is in plain sight.
    """
    env = {key: value for key, value in os.environ.items() if not key.startswith("GITLEAKS_")}
    with tempfile.TemporaryDirectory() as scratch:
        report, config = os.path.join(scratch, "report.json"), os.path.join(scratch, "config.toml")
        with open(config, "w", encoding="utf-8") as handle:
            handle.write(GITLEAKS_CONFIG)
        base = ["gitleaks", "git", "--pre-commit", "--staged", "--no-banner", "--redact", "--exit-code", "0",
                "--config", config, "--report-format", "json", "--report-path", report]
        proc = None
        for extra in (["--ignore-gitleaks-allow", "--max-archive-depth", "2"], ["--ignore-gitleaks-allow"], []):
            proc = run(base + extra + [root], cwd=root, timeout=900, env=env)
            if proc.returncode == 0 or "unknown flag" not in proc.stderr.decode("utf-8", "replace"):
                break  # an older gitleaks lacks the newer flags: run it with the ones it has
        if proc.returncode != 0 or not os.path.exists(report):
            raise RecordError("the secret check (gitleaks) did not run, so nothing was committed:\n%s"
                              % said(proc)[-800:])
        with open(report, encoding="utf-8") as handle:
            return json.load(handle) or []


def cleared_lines(root: str) -> set:
    """(path, line) pairs the record's .gitleaksignore clears, whatever rule named them."""
    cleared = set()
    try:
        with open(os.path.join(root, ".gitleaksignore"), encoding="utf-8", errors="surrogateescape") as handle:
            for entry in handle:
                parts = entry.strip().rsplit(":", 2)
                if len(parts) == 3 and not entry.startswith("#"):
                    cleared.add((parts[0], parts[2]))
    except OSError:
        pass
    return cleared


def archive_kind(head: bytes):
    """The archive or compressed format a file's first bytes announce, or None."""
    if head[:4] in (b"PK\x03\x04", b"PK\x05\x06"):
        return "zip"
    if head[:3] == b"\x1f\x8b\x08":
        return "gzip"
    if head[:3] == b"BZh" and head[3:4].isdigit() and head[4:10] == b"1AY&SY":
        return "bzip2"
    if head[:6] == b"\xfd7zXZ\x00":
        return "xz"
    if head[:4] == b"\x28\xb5\x2f\xfd":
        return "zstd"
    if head[257:262] == b"ustar":
        return "tar"
    return None


class OverBudget(Exception):
    """The sync's archive reading budget ran out."""


class Unreadable(Exception):
    """Part of an archive cannot be opened here; carries the reason."""


class Prefixed:
    """A stream with the bytes already read from its head put back in front."""

    def __init__(self, head: bytes, stream):
        self.head, self.stream = head, stream

    def read(self, size=-1):
        if size is None or size < 0:
            out, self.head = self.head + self.stream.read(), b""
            return out
        out, self.head = self.head[:size], self.head[size:]
        if len(out) < size:
            out += self.stream.read(size - len(out))
        return out


class SecretScan:
    """The built-in check over one sync's staged files, inside archives as well.

    A hit is reported against the staged path that holds it. Inside an archive it is named
    archive!member (archive!inner!member one level down) and inside a lone compressed file
    by that file, with the line counted in what was unpacked: the names gitleaks 8.30 gives,
    so a line written to .gitleaksignore for either check clears it.
    """

    def __init__(self, cleared: set, hold, budget: int):
        self.cleared, self.hold, self.left = cleared, hold, budget
        self.partial = {}  # staged path -> why part of it was not read

    def note(self, rel: str, why: str) -> None:
        self.partial.setdefault(rel, why)

    def scan_stream(self, stream, rel: str, inside: str, limit=None) -> None:
        """Run every pattern over a stream in chunks. Without a limit, reads count against the budget."""
        carry, line, read = b"", 1, 0
        while True:
            if limit is None:
                want = min(SCAN_CHUNK, self.left)
                if want <= 0:
                    if stream.read(1):
                        raise OverBudget()
                    return
            else:
                want = min(SCAN_CHUNK, limit - read)
                if want <= 0:
                    return
            chunk = stream.read(want)
            if not chunk:
                return
            read += len(chunk)
            if limit is None:
                self.left -= len(chunk)
            buf = carry + chunk
            hits = sorted((match.start(), rule) for rule, pattern in SECRET_PATTERNS for match in pattern.finditer(buf))
            at, number = 0, line
            for start, rule in hits:
                number += buf.count(b"\n", at, start)
                at = start
                if (inside, str(number)) not in self.cleared:
                    self.hold(rel, rule, number, inside)  # one rescanned in the overlap is the same place
            carry = buf[-SCAN_OVERLAP:]
            line += buf.count(b"\n", 0, len(buf) - len(carry))

    def scan_file(self, rel: str, path: str) -> None:
        with open(path, "rb") as handle:
            head = handle.read(512)
            handle.seek(0)
            kind = archive_kind(head)
            if kind is None:
                self.scan_stream(handle, rel, rel, limit=max(MAX_BYTES, 1 << 20) * 64)
                return
            try:
                self.scan_archive(kind, handle, rel, rel, 1, path)
            except OverBudget:
                self.note(rel, "past the %s the check reads inside archives on one sync" % human(ARCHIVE_SCAN_BYTES))
            except Unreadable as why:
                self.note(rel, str(why))
            except Exception as exc:  # an archive that will not read to its end gets a notice, never a failed sync
                self.note(rel, "it could not be read to its end (%s)" % type(exc).__name__)

    def scan_archive(self, kind: str, stream, rel: str, inside: str, depth: int, path=None) -> None:
        if kind == "zip":
            if path is None:
                body = stream.read(NESTED_ZIP_MAX + 1)
                if len(body) > NESTED_ZIP_MAX:
                    raise Unreadable("a zip inside it is over %s" % human(NESTED_ZIP_MAX))
                stream = io.BytesIO(body)
            with zipfile.ZipFile(stream) as archive:
                for info in archive.infolist():
                    if info.is_dir():
                        continue
                    if info.flag_bits & 0x1:
                        self.note(rel, "a member is encrypted")
                        continue
                    with archive.open(info) as member:
                        self.scan_member(member, rel, inside + "!" + info.filename, depth)
        elif kind == "tar":
            with tarfile.open(fileobj=stream, mode="r|") as archive:
                for info in archive:
                    if info.isfile():
                        self.scan_member(archive.extractfile(info), rel, inside + "!" + info.name, depth)
        elif kind == "zstd":
            if path is None:
                raise Unreadable("a zstd stream inside an archive is not opened")
            if not shutil.which("zstd"):
                raise Unreadable("zstd is not installed on this machine")
            proc = subprocess.Popen(["zstd", "-dcq", "--", path], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
            try:
                self.scan_compressed(proc.stdout, rel, inside, depth)
                # A tar walk stops at the archive's end marker; what follows is padding, and
                # waiting on zstd to write it into a pipe nobody reads would never return.
                if not proc.stdout.read(1) and proc.wait() != 0:
                    raise Unreadable("zstd could not read it to its end")
            finally:
                proc.stdout.close()
                if proc.poll() is None:
                    proc.kill()
                    proc.wait()
        else:
            if kind == "gzip":
                opened = gzip.GzipFile(fileobj=stream)
            elif kind == "bzip2":
                import bz2  # imported here: a Python built without it still syncs
                opened = bz2.BZ2File(stream)
            else:
                import lzma
                opened = lzma.LZMAFile(stream)
            with opened:
                self.scan_compressed(opened, rel, inside, depth)

    def scan_compressed(self, stream, rel: str, inside: str, depth: int) -> None:
        """One decompressed stream: a tar is walked member by member, anything else is one file."""
        head = stream.read(512)
        if archive_kind(head) == "tar":
            self.scan_archive("tar", Prefixed(head, stream), rel, inside, depth)
        else:
            self.scan_member(Prefixed(head, stream), rel, inside, depth)

    def scan_member(self, stream, rel: str, inside: str, depth: int) -> None:
        head = stream.read(512)
        body = Prefixed(head, stream)
        kind = archive_kind(head)
        if kind and depth < ARCHIVE_DEPTH:
            try:
                self.scan_archive(kind, body, rel, inside, depth + 1)
                return
            except OverBudget:
                raise
            except Unreadable as why:
                self.note(rel, str(why))
            except Exception as exc:
                self.note(rel, "an archive inside it could not be read to its end (%s)" % type(exc).__name__)
            return
        if kind:
            self.note(rel, "archives nested more than %d deep are read as plain bytes" % ARCHIVE_DEPTH)
        self.scan_stream(body, rel, inside)


def scan_staged(root: str):
    """Check the staged files for anything shaped like a credential.

    Returns ({path: [where]}, {path: why}): the files to hold back, each place written
    path:rule:line, which is also the line that clears a false alarm when added to the
    record's .gitleaksignore; and the files recorded although part of them went unread.
    """
    mode = os.environ.get("CAMPAIGN_RECORD_SCANNER", "builtin")
    paths = staged(root, "AMT")
    if not paths or mode == "off":
        return {}, {}
    wanted, held, flagged = set(paths), {}, set()

    def hold(path, rule, line, inside=None):
        inside = inside or path
        if (inside, str(line)) not in flagged:
            flagged.add((inside, str(line)))
            held.setdefault(path, []).append("%s:%s:%s" % (mask(inside), rule, line))

    if mode != "builtin" and shutil.which("gitleaks"):
        for item in gitleaks_findings(root):
            inside = item.get("File") or ""
            path = inside.split("!", 1)[0]  # a hit inside an archive is reported as archive!member
            if path in wanted:
                line = item.get("StartLine", "?")
                flagged.add((inside, str(line)))
                where = item.get("Fingerprint") or "%s:%s:%s" % (inside, item.get("RuleID", "secret"), line)
                if where not in held.setdefault(path, []):
                    held[path].append(where)
    scan = SecretScan(cleared_lines(root), hold, ARCHIVE_SCAN_BYTES)
    for rel in paths:
        if mask(rel) != rel:
            hold(rel, "credential-in-file-name", 0)
        try:
            scan.scan_file(rel, os.path.join(root, rel))
        except OSError:
            continue
    return held, scan.partial


def local_clashes(root: str, theirs: str):
    """Paths the merge would write where this machine holds something the record does not.

    Git overwrites an ignored file without a word and stops with its own message on the
    rest, so both are found here first: a file of this machine's at a path another writer
    records, and a recorded file changed here in a way the sync kept out (size, a held
    secret) that another writer changed too.
    """
    base = text(git(root, "merge-base", "HEAD", theirs))
    incoming = nul_list(git(root, "diff", "--name-only", "-z", "--no-renames", base, theirs))
    tracked = set(nul_list(git(root, "ls-files", "-z")))
    differs = set(nul_list(git(root, "diff", "--name-only", "-z", "--no-renames", "HEAD")))
    own, changed = [], []
    for rel in incoming:
        if rel in tracked:
            if rel in differs:
                changed.append(rel)
            continue
        if git(root, "cat-file", "-e", "%s:%s" % (theirs, rel), check=False).returncode != 0:
            continue  # the other writer deleted it; nothing is written here
        probe, parts = root, rel.split("/")
        for depth, part in enumerate(parts):
            probe = os.path.join(probe, part)
            last = depth == len(parts) - 1
            if not os.path.lexists(probe):
                break
            if last or not os.path.isdir(probe) or os.path.islink(probe):
                if last and os.path.isfile(probe) and not os.path.islink(probe):
                    same = text(git(root, "hash-object", "--", probe, check=False))
                    if same and same == text(git(root, "rev-parse", "%s:%s" % (theirs, rel), check=False)):
                        break  # byte for byte what the other writer recorded
                own.append(rel)
                break
    return own, changed


def merge_remote(root: str, branch: str) -> str:
    """Bring in what other writers pushed. Returns what happened, for the summary line."""
    proc = git(root, "fetch", "-q", "origin", "+refs/heads/%s:refs/remotes/origin/%s" % (branch, branch),
               check=False, timeout=300)
    if proc.returncode != 0:
        raise RecordError(unreachable(root) + "\n" + said(proc), status=3)
    theirs = "refs/remotes/origin/" + branch
    if git(root, "merge-base", "--is-ancestor", theirs, "HEAD", check=False).returncode == 0:
        return "nothing new from others"
    if git(root, "merge-base", "HEAD", theirs, check=False).returncode != 0:
        raise RecordError(
            "not pushed: %s on the remote was opened separately, by another machine or session, and shares no "
            "history with this folder. Your commit is kept. To join theirs, open an empty folder with "
            "`record.py open` and copy your line folders in. To keep this one as its own campaign, rename it: "
            "git -C %s branch -m %s<other name>" % (branch, root, PREFIX), status=2)
    tracked = set(nul_list(git(root, "ls-files", "-z")))
    locks = [rel for rel in nul_list(git(root, "ls-tree", "-r", "-z", "--name-only", theirs))
             if LOCK_LEFT.match(rel) and rel not in tracked and os.path.isfile(os.path.join(root, rel))]
    if locks:  # an older version recorded theirs, and git writes over no untracked file: record ours too, as it did
        add_paths(root, locks)
        if staged(root, "AMT"):
            git(root, "commit", "-q", "-m", "docs(%s): lock files the record already holds" % branch,
                "-m", "from %s" % socket.gethostname(), env=identity_env(root))
    own, changed = local_clashes(root, theirs)
    if own or changed:
        lines = ["not pushed, and no file was touched. What this machine committed is kept here."]
        if own:
            lines.append("Another writer recorded these paths, and this machine has its own files there that are "
                         "not in the record: %s. Move or rename yours, then sync again." % ", ".join(map(mask, own)))
        if changed:
            lines.append("Another writer changed these recorded files, and this machine's copies hold changes the "
                         "record does not have (too large, a held-back secret, or written during this sync): %s. "
                         "Move your copy aside, sync, then put back what you need." % ", ".join(map(mask, changed)))
        raise RecordError("\n".join(lines), status=2)
    gdir = git_dir(root)
    writable = writable_frozen(root)
    proc = git(root, "merge", "-q", "--no-edit", theirs, check=False, env=identity_env(root))
    if proc.returncode == 0:
        protect_frozen(root, keep=writable)
        return "merged what others pushed"
    detail = said(proc)
    clashing = nul_list(git(root, "diff", "--name-only", "-z", "--diff-filter=U", check=False))
    if os.path.exists(os.path.join(gdir, "MERGE_HEAD")):
        git(root, "merge", "--abort")
    if clashing:
        raise RecordError(
            "not pushed: this machine and another writer both changed %s. Your commit is kept and no file "
            "was touched. One writer owns each of those files: take the other writer's version or yours "
            "(git -C %s merge origin/%s, then edit and commit), and sync again."
            % (", ".join(map(mask, clashing)), root, branch),
            status=2,
        )
    raise RecordError("not pushed: git could not merge what others pushed, and no file was touched. What this "
                      "machine committed before is still committed here.\n%s" % detail, status=2)


def unreachable(root: str) -> str:
    head = text(git(root, "rev-parse", "--short", "-q", "--verify", "HEAD", check=False)) or "nothing yet"
    return ("not pushed: could not reach %s. What this machine committed is kept here (%s); sync again when "
            "the remote answers." % (clean_url(origin_url(root)), head))


def push(root: str, branch: str) -> str:
    url = origin_url(root)
    refusal = publishes(push_url(root) or url)
    if refusal:
        head = text(git(root, "rev-parse", "--short", "HEAD"))
        raise RecordError("not pushed: %s What this machine committed is kept here (%s)." % (refusal, head), status=3)
    for _ in range(PUSH_ATTEMPTS):
        try:
            there = remote_head(url, branch, status=3)
        except RecordError as error:
            raise RecordError(unreachable(root) + "\n" + str(error), status=3)
        merged = merge_remote(root, branch) if there else "first push"
        proc = git(root, "push", "-q", "origin", "HEAD:refs/heads/" + branch, check=False, timeout=600)
        if proc.returncode == 0:
            return merged
        known = text(git(root, "rev-parse", "-q", "--verify", "refs/remotes/origin/" + branch, check=False))
        try:
            if remote_head(url, branch, status=3) not in ("", known):
                continue  # another writer pushed between our merge and our push: merge again
        except RecordError:
            pass
        detail = said(proc)
        if "GH007" in detail:
            detail += ("\nGitHub refused the email address on the commit. Set CAMPAIGN_RECORD_EMAIL to the "
                       "account's no-reply address and run open again.")
        raise RecordError("not pushed: the remote refused the push. What this machine committed is kept here.\n%s"
                          % detail, status=3)
    raise RecordError("not pushed: lost the race to another writer %d times. Your commit is kept; sync again."
                      % PUSH_ATTEMPTS, status=3)


def lock(root: str):
    handle = open(os.path.join(git_dir(root), "campaign-record.lock"), "w")
    deadline = time.monotonic() + LOCK_WAIT_SECONDS
    while True:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return handle
        except OSError:
            if time.monotonic() > deadline:
                raise LockHeld("another sync has held %s for over %d seconds" % (root, LOCK_WAIT_SECONDS))
            time.sleep(0.5)


def by_folder(sizes: dict) -> str:
    totals = {}
    for rel, size in sizes.items():
        top = rel.split("/", 1)[0] + ("/" if "/" in rel else "")
        totals[top] = totals.get(top, 0) + size
    ranked = sorted(totals.items(), key=lambda item: -item[1])[:6]
    return " · ".join("%s %s" % (name, human(size)) for name, size in ranked)


OLDER_VERSION = {
    "size": "grew past the size limit",
    "build-output": "is now a compiled binary",
    "link": "is now a link that points outside the folder",
    "credential-file": "has a credential file's name",
}


def left_out_lines(root: str, rows, held: dict, skipped, unreadable=(), partial=None) -> list[str]:
    """What a reader would assume is in the record and is not."""
    lines = []
    for rel, places in sorted(held.items()):
        lines.append("  held back, possible secret: %s" % mask(rel))
        lines.extend("      %s" % place for place in places)
    for reason, _size, _digest, path in rows:
        if reason == "nested-checkout":
            lines.append("  not recorded, has its own git: %s" % mask(path))
        elif reason == "credential-file" and not is_tracked(root, path):
            lines.append("  kept on this machine, a credential file by its name: %s" % mask(path))
        elif reason in OLDER_VERSION and is_tracked(root, path):
            lines.append("  %s, the record keeps its older version: %s" % (OLDER_VERSION[reason], mask(path)))
    for rel in skipped:
        lines.append("  could not be read this time, left for the next sync: %s" % mask(rel))
    for rel in unreadable:
        lines.append("  could not be opened, so nothing in it is recorded or listed: %s" % mask(rel))
    for rel, why in sorted((partial or {}).items()):
        if rel not in held:
            lines.append("  recorded, but only partly checked for secrets (%s): %s" % (why, mask(rel)))
    if held:
        lines.append("  a held-back file stays on this machine. Read each flagged line (path:rule:line). Remove a real "
                     "credential; clear a false alarm by adding that exact path:rule:line to %s"
                     % os.path.join(root, ".gitleaksignore"))
    return lines


def print_plan(branch, added, removed, sizes, rows, off_note, extra) -> None:
    total = sum(sizes.values())
    print("record: plan for %s. Nothing is committed or pushed." % branch)
    print("  would commit %d files, %s%s" % (len(added), human(total),
                                             ", and remove %d" % len(removed) if removed else ""))
    if sizes:
        print("  by folder: " + by_folder(sizes))
        for rel, size in sorted(sizes.items(), key=lambda item: -item[1])[:5]:
            print("    %s  %s" % (human(size), rel))
    if off_note:
        print("  " + off_note)
        for _reason, size, _digest, path in sorted(rows, key=lambda row: -(row[1] or 0))[:5]:
            if size:
                print("    %s  %s" % (human(size), path))
    for line in extra:
        print(line)
    if total > MAX_COMMIT_BYTES:
        print("  over the %s a single sync may send: add .gitignore lines for what should stay on this machine"
              % human(MAX_COMMIT_BYTES))


def board_entries(board: str, name: str) -> list[str]:
    """What a board says under each `<name>:` header, one entry per bullet, wrapped lines joined."""
    entries, inside, bare = [], False, False
    for line in board.splitlines():
        words = line.lstrip(" \t>*_`#-")
        bullet = re.match(r"\s*(?:[-*\u2022]|\d+[.)])\s+(.*)", line)
        if words.lower().startswith(name) and words[len(name):].lstrip("*_` ").startswith(":"):
            entries.append(words.split(":", 1)[1].strip("*_` "))
            inside, bare = True, not entries[-1]
        elif inside and bullet and (bare or line[:1] in (" ", "\t")):
            entries.append(bullet.group(1).strip())
        elif inside and line[:1] in (" ", "\t") and line.strip():
            entries[-1] = (entries[-1] + " " + line.strip()).strip()
        else:
            inside = False
    return [entry for entry in entries if entry]


# An operator's words that keep a result back: "don't send that one", "sit on it", "not yet". A quote
# with none of them approved something else, and "go ahead, no problem" holds nothing.
KEEP_BACK = re.compile(
    r"\b(?:not|never|no|nothing|don.?t|cannot|can.?t|won.?t|nah)\b[^.;,!?]{0,30}\b(?:fil|submi|send|post|publish|upload|ent(?:er|r)|shar)"
    r"|\bnot (?:yet|now|until|before)\b|\bstop (?:fil|submitt|send|post)ing\b"
    r"|(?<!don't )(?<!don\u2019t )(?<!dont )(?<!not )\b(?:hold|wait|pause|skip|sit on|hang on|leave (?:it|that|this|them)|"
    r"keep (?:it|that|this|them|the|our)|save (?:it|that|this|them)|private)\b", re.I)
# What only the operator can answer, so asking them does keep a result back while they decide.
OPERATORS_CALL = re.compile(r"(?<!\bno )(?<!\bno new )\b(?:fees?|stak(?:e|es|ing)|paid entry|accounts?|team up|(?:join|merge)\w* a team|discovery)\b", re.I)


def held_for_a_reason(hold: str) -> bool:
    """Whether a `held:` entry holds nothing, or names a limit somebody outside the campaign set.

    Telling the operator about a hold does not settle it: a campaign once kept its best result off
    the board that way for a day of new bests. Neither does the operator's yes to an earlier entry,
    so their words count only when they say to keep it back.
    """
    if re.match(r"(none|nothing)(\s+(is|held|yet|now|today))*\s*($|[^\w\s]|as of\b|since\b)", hold, re.I):
        return True
    if re.search(r"\bno truthful wording\b", hold, re.I):
        return True
    if re.search(r"\bown choice\b", hold, re.I):
        return False
    if re.search(r"\basked the operator \d{4}-\d\d-\d\d", hold, re.I) and OPERATORS_CALL.search(hold):
        return True
    quotes = [q for pair in re.findall(r'"([^"]*)"|\u201c([^\u201d]*)\u201d', hold) for q in pair]
    if re.search(r"https?://", hold) and any(len(q) >= 12 for q in quotes):
        return True
    if re.search(r"\boperator[\s,:(]+(?:on\s+)?\d{4}-\d\d-\d\d", hold, re.I):
        return any(KEEP_BACK.search(q) for q in quotes)
    return False


HOURS = r"(?<![a-z])(?:hours?|hrs?|h)\b|\b(?:core|cpu|gpu|thread|machine)-days?\b"
# "4 core-hours against 900", or a clause that speaks of the leaders' hours. A tally such as
# "512 files against 512" says nothing about how long anyone searched.
LEADERS_HOURS = re.compile(
    r"(?:%(h)s)(?:[^\u00b7;,.]|,(?!\s*\d)|\.(?!\s)){0,60}?\b(?:against|vs)\b"
    r"|\b(?:leaders?|theirs|rivals?(?!\.md))\b[^\u00b7;]{0,60}?(?:%(h)s)"
    r"|(?:%(h)s)[^\u00b7;]{0,60}?\b(?:leaders?|theirs|rivals?(?!\.md))\b" % {"h": HOURS}, re.I)


def board_reminders(root) -> list[str]:
    """What the board leaves unsaid about results that are not filed, and about the leaders.

    A campaign can sit on a better result, its own or a public one, because of a limit nobody
    outside it set. Two board lines say so, `public:` and `held:`. This names a missing line and
    each hold that quotes neither a rule with its link nor the operator's dated words against it.
    It can also change methods for weeks while the leaders simply search ten times longer, so it
    asks for their hours beside ours, and for notes on how they work. More hours are wasted on a
    search that cannot make a gain somebody already made, so where a public result exists it asks
    whether ours repeats one.
    It reads words only: a board's figures are free text.
    """
    try:
        with open(os.path.join(root, "BOARD.md"), encoding="utf-8-sig", errors="replace") as handle:
            board = handle.read()
    except OSError:
        return []
    lines = []
    if not board_entries(board, "public"):
        lines.append("  BOARD.md has no `public:` line: the best result anyone can download, as the frozen scorer "
                     "printed it, and the quoted rule on using it (`public: none` when there is none)")
    holds = board_entries(board, "held")
    if not holds:
        lines.append("  BOARD.md has no `held:` line: each result better than what is filed, and what keeps it back "
                     "(`held: none` when nothing is)")
    for hold in holds:
        if held_for_a_reason(hold):
            continue
        lines.append("  held back with no quoted rule and link: %s"
                     % (hold if len(hold) <= 240 else hold[:240].rstrip() + "..."))
        lines.append("    see what really keeps it back. It waits for a rule, quoted with its link; the operator's "
                     "words against filing it, quoted with `operator, <YYYY-MM-DD>`; a fee, a stake, an account, a team "
                     "or a possible discovery they are deciding on (`asked the operator <YYYY-MM-DD>`); or a question "
                     "the hosts have not answered, so look for their answer now. With none of these, file it now: a yes "
                     "to an earlier entry is no limit on this one, and neither is having told the operator")
    if not any(LEADERS_HOURS.search(entry) for entry in board_entries(board, "today")):
        lines.append("  BOARD.md's `today:` line does not set our search hours beside the leaders': "
                     "`today: ... <our core-hours> against <theirs, with the link, or "
                     "\"leaders' hours unknown\" after looking>`. At a tenth of theirs, more hours come before "
                     "another method. Where people judge, or nobody has solved it, write \"leaders' hours do not apply\"")
    public = board_entries(board, "public")
    if public and not re.match(r"(?:none|no|nothing|n/a)\b", public[0], re.I) and not board_entries(board, "known step"):
        lines.append("  BOARD.md has no `known step:` line: start our search from a file a rival has since improved, let "
                     "every run finish, and write whether it makes that gain and in how long. When it cannot, compare "
                     "the two files and look for a move it lacks before buying more hours. `known step: none public` "
                     "after looking for such a pair; `known step: does not apply` where people judge, the entry plays "
                     "live, or no search of ours makes files")
    if not os.path.isfile(os.path.join(root, "rivals.md")):
        lines.append("  no rivals.md: how each leader or past winner got there, with links, and what they do that we cannot")
    return lines


# A line about holds: `held:`, `## Held`, `Held back: x`, `held (operator, Jan 1): x`, a table's `| held | why |`.
HELD_LINE = re.compile(r"[>*_`#|+\- \t]{0,6}held(?:[- ]back)?\b(?!-)", re.I)
# What ends it: another of the board's own lines, or a main heading. Any other "word:" may be a held
# entry with its reason, or a wrapped sentence.
NEXT_KEY = re.compile(
    r"(?:[-*] )?[*_]{0,3}(?:record|target|closes|worth|ours|public|gap|known step|scorer|machines|spen[dt]|budgets?|today|next|"
    r"dead ends|gates|rivals|leaders?|filing|filed|status|fresh selection|round \d+)[*_]{0,3}:|#{1,2}\s", re.I)
# After a plain `held: none`, a paragraph with a bold heading of two words or more ("**January 4 start: ...")
# is about something else, unless the heading itself sounds like a hold.
HELD_NONE = re.compile(r"[^:]*:[*_`\s]*none[*_`]*\s*(?:\.(?:\s|$)|$)", re.I)
BOLD_HEADING = re.compile(r"(?![^:]*\b(?:not?|held|hold|stop|never|until|except|but|wait\w*|all|any|every\w*)\b)\*\*[^*:\s]+\s[^*:]*:", re.I)
PACKED = {".zip", ".gz", ".tgz", ".bz2", ".xz", ".zst", ".tar", ".csv", ".json", ".jsonl", ".txt", ".parquet", ".npz"}


def held_lines(board: str) -> list[str]:
    """Every line of a board that may say what is held, past blank lines, loose bullets and wrapped text.

    `board_entries` reads the tidy form and stops at the first line out of place, which is right for
    a reminder. Here a line missed is an entry filed against a ruling, so this reads on until the
    board plainly turns to something else.
    """
    lines, inside, none = [], False, False
    for line in board.splitlines():
        if HELD_LINE.match(line) and (not inside or line[:1] not in (" ", "\t")):
            inside, none = True, bool(HELD_NONE.match(line))
        elif NEXT_KEY.match(line) or (none and BOLD_HEADING.match(line)):
            inside = False
        if inside:
            lines.append(line.strip())
    return lines


def entry_pattern(name: str):
    """Matches an entry's file name on a board, with or without what it is packed in."""
    word = os.path.basename(os.path.normpath(name.strip()))
    known = {word}
    while True:
        stem, ending = os.path.splitext(word)
        if not ending or ending[1:].isdigit():  # a score, 0.8087, is not a file called 0
            break
        known.add(stem)
        word = stem
        if os.path.splitext(word)[1].lower() not in PACKED:
            break
    # Whole names only: weave7r is not weave7gr, 8 is not 8.5, and run-1 is not run-12 or run-1-b.
    return re.compile(r"(?<![\w-])(?<!\d\.)(?:%s)(?![\w-])(?!\.\d)"
                      % "|".join(re.escape(each) for each in sorted(known, key=len, reverse=True)), re.I)


def holds_everything(line: str) -> bool:
    """Whether a `held:` line, a bullet or a table row opens with all, any or every: a hold that names nobody."""
    if HELD_LINE.match(line):
        line = line.partition(":")[2]
    elif not re.match(r"[-*+\u2022|]|\d+[.)]\s", line):
        return False  # a wrapped sentence may open with "all"
    return bool(re.match(r"(?:[-*+\u2022|>_`\"\s]|\d+[.)]\s)*(?:all|any|every)(?:thing)?\b", line, re.I))


def holds_naming(board: str, names) -> list[tuple[str, str]]:
    """Each (name, line) where the board's words on holds name one of these entries, or hold everything.

    Any mention counts, even "none, but not weave2r" or "weave8r replaced it": a job that stops by
    mistake says why and can be run again, and an entry filed by mistake cannot be taken back.
    """
    lines = [line.replace("\\", "") for line in held_lines(board)]  # my\_entry is how markdown writes my_entry
    found = []
    for name in names:
        pattern = entry_pattern(name)
        found.extend((name, line) for line in lines if pattern.search(line) or holds_everything(line))
    return found


def cmd_held(args) -> int:
    path = os.path.join(os.path.abspath(args.root), "BOARD.md")
    if not all(name.strip().strip("/.") for name in args.names):
        raise RecordError("an entry's name is empty, so nothing was checked: do not file")
    try:
        with open(path, encoding="utf-8-sig", errors="replace") as handle:
            board = handle.read()
    except OSError as error:
        raise RecordError("cannot read %s (%s), so nothing says this entry may go in: do not file" % (path, error.strerror))
    if not board_entries(board, "held"):
        raise RecordError("%s has no `held:` line, so nothing says this entry may go in: do not file. "
                          "Write `held: none` when nothing is held" % path)
    found = holds_naming(board, args.names)
    for name, line in found:
        print("held: %s, by %s: %s" % (name, path, line))
    if found:
        print("do not file it. Once the reason is settled, take the name out of what BOARD.md says is held and run this again")
        return 1
    print("not held: nothing %s says is held names %s" % (path, ", ".join(args.names)))
    return 0


def cmd_sync(args) -> int:
    root = os.path.abspath(args.root)
    if not is_record_top(root):
        raise RecordError("%s is not a record checkout yet: run `record.py open %s --repo <checkout>` first" % (root, root))
    branch = current_branch(root)
    if not branch.startswith(PREFIX):
        raise RecordError("%s is on %s, not a %s branch" % (root, branch, PREFIX + "<name>"))
    if args.message:
        for rule, pattern in SECRET_PATTERNS:
            if pattern.search(args.message.encode("utf-8", "surrogateescape")):
                raise RecordError("nothing was committed: the -m message holds what looks like a credential (%s). "
                                  "A commit message is pushed as written; reword it." % rule)
    held_lock = lock(root)
    try:
        if os.path.exists(os.path.join(git_dir(root), "MERGE_HEAD")):
            raise RecordError("%s has a merge in progress: finish it (git commit) or drop it (git merge --abort), then sync" % root)
        ensure_checkout(root)
        support_files(root)
        renew_script(root)
        cache = HashCache(root)
        listing_path(root)  # a moved folder drops its old listing here, before the removal is staged
        gone = [rel for rel in nul_list(git(root, "ls-files", "-z", "--deleted")) if rel.startswith("off-git/")]
        stage, off, unreadable = classify(root)
        rows = off_rows(root, off, cache)
        listing = write_listing(root, rows)
        skipped = add_paths(root, stage + gone + [listing])  # a listing that emptied out is staged as a removal
        held, partial = scan_staged(root)
        if held:
            unstage(root, sorted(held))
            off.extend(("possible-secret", rel) for rel in held)
            rows = off_rows(root, off, cache)
            listing = write_listing(root, rows)
            add_paths(root, [listing])
        cache.save()

        added, removed = staged(root, "AMT"), staged(root, "D")
        sizes = {}
        for rel in added:
            try:
                sizes[rel] = os.lstat(os.path.join(root, rel)).st_size
            except OSError:
                sizes[rel] = 0
        total = sum(sizes.values())
        off_note = ""
        if rows:
            reasons = {}
            for reason, _size, _digest, _path in rows:
                reasons[reason] = reasons.get(reason, 0) + 1
            off_note = "%d paths not in git (%s; %s in files), listed in %s" % (
                len(rows), ", ".join("%s %d" % item for item in sorted(reasons.items())),
                human(sum(size for _reason, size, _digest, _path in rows if size)), listing)
        extra = left_out_lines(root, rows, held, skipped, unreadable, partial)

        if args.plan:
            reset_index(root)
            print_plan(branch, added, removed, sizes, rows, off_note, extra)
            return 0

        if total > MAX_COMMIT_BYTES:
            reset_index(root)
            raise RecordError(
                "not committed: this sync would send %s in %d files, over the %s a single sync may send. "
                "By folder: %s. Add a .gitignore line in %s for what should stay on this machine, then sync again "
                "(or set CAMPAIGN_RECORD_MAX_COMMIT_BYTES when all of it belongs in the record)."
                % (human(total), len(added), human(MAX_COMMIT_BYTES), by_folder(sizes), root))

        committed = len(added) + len(removed)
        if committed:
            subject = "docs(%s): %s" % (branch, args.message or "sync")
            git(root, "commit", "-q", "-m", subject, "-m", "from %s" % socket.gethostname(), env=identity_env(root))
        if not has_head(root):
            print("record: %s has nothing to record yet" % branch)
            return 0
        url = origin_url(root)
        outcome = "kept on this machine only (no remote)"
        if url:
            outcome = "pushed (%s)" % push(root, branch)
        head = text(git(root, "rev-parse", "--short", "HEAD"))
        parts = ["record: %s at %s" % (branch, head), outcome, "%d files in this commit" % committed]
        if off_note:
            parts.append(off_note)
        print(" · ".join(parts))
        for line in extra + board_reminders(root) + case_reminders(root):
            print(line)
        link = web_url(url, branch)
        if link:
            print("  " + link)
        return 0
    finally:
        held_lock.close()


def cmd_list(args) -> int:
    url = origin_url(os.path.abspath(args.checkout))
    if not url:
        raise RecordError("%s has no remote named origin" % args.checkout)
    rows = remote_campaigns(url)
    if not rows:
        print("no campaigns on %s" % clean_url(url))
        return 0
    for name, sha in rows:
        print("%s\t%s\t%s" % (name, sha[:9], web_url(url, PREFIX + name) or clean_url(url)))
    return 0


# Scored tries. `try` runs the scorer the record declares and writes the line itself, so every
# line it writes has the same fields and the log can be ranked by code; `tries` ranks them.
# Lines written any other way (a result of several numbers, a note, a hand-rolled appender) stay
# valid lines of the log: they are counted and never ranked.

SCORER_FILE = "frozen/scorer.json"
TRY_LOG = "tries.jsonl"
CASE_FILE = "cases.jsonl"  # beside the scorer, not part of it: a case added later leaves the tries comparable
LINE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
# A copy still being written, or left by a writer that was killed (scratch_beside).
SCRATCH_COPY = re.compile(r"tries/[^/]+/[^/]+\.part-\d+-[0-9a-f]{8}(?:/|\Z)")
PLAIN_LOCK = ".campaign-record.lock"  # append_lock's, in a folder that is not a git checkout
# That lock and the one round.py keeps beside a plain folder's rounds. The folder, or one it is in, can become
# a record later. In a kept candidate a file of that name is the candidate's own.
LOCK_LEFT = re.compile(r"(?s)(?!(?:.*/)?tries/[^/]+/[^/]+/)(?:.*/)?(?:%s|rounds/\.r\d+\.lock)\Z" % re.escape(PLAIN_LOCK))
KEPT_COPY = re.compile(r"tries/[^/.\0][^/\0]*/[^/.\0][^/\0]*\Z")  # the path a line gives for the copy `try` kept
OUT_KEEP = 4000  # characters of the scorer's output kept on a line

SCORER_HELP = """\
Declare the scorer in %s, one entry per scorer:
  {"main": {"run": ["python3", "-I", "frozen/score.py", "{candidate}"],
            "read": "json", "score": "score", "valid": "valid", "better": "higher",
            "pin": {"instance": "n=64"}, "timeout": 600}}
run is the command, started in the record's folder without a shell; {candidate} becomes the
path of the kept copy. A folder candidate is scored on a copy of the kept one that is deleted
after the run, so what the scorer writes there is not kept. The result is what the command had
printed when its own process ended: what it left running in its process group is stopped then.
read says where the number is: "json" (the key named by score, in the JSON object the scorer
prints), "number" (the last line printed is the number) or "regex" (score is a pattern with
one group; its last match is the number). better is "higher" or "lower". Optional: valid names a key that must be true, pin lists keys that must equal the
values given (the instance a score is for), candidate is "file" (the default) or "folder",
files lists the files that make up this scorer (default: every file under frozen/ except what
a run leaves there: __pycache__, .pyc, .DS_Store; a link there to a file counts as that file,
so a machine where the link leads nowhere or to other bytes has another scorer, and a link to
a folder is not followed, so list what a scorer reads through one), ok_exit lists
the exit statuses that are not a failure (default: 0).
Tries are ranked within one declared scorer and never across two. A record that covers several
sizes or cases declares one scorer for each, every one pinned to its own: left unpinned, a
larger problem's solution outranks a smaller one's and is handed to workers as the best start.""" % SCORER_FILE


def load_scorer(root: str, name=None):
    """The scorer a try runs, as (name, declaration). Refuses when none is declared or the choice is open."""
    path = os.path.join(root, SCORER_FILE)
    nothing = "Nothing was scored and nothing was written."
    try:
        with open(path, encoding="utf-8") as handle:
            declared = json.load(handle)
    except FileNotFoundError:
        raise RecordError("%s declares no scorer. %s\n%s" % (root, nothing, SCORER_HELP))
    except (OSError, ValueError) as error:
        raise RecordError("%s cannot be read (%s). %s" % (path, error, nothing))
    if not isinstance(declared, dict) or not declared or not all(isinstance(spec, dict) for spec in declared.values()):
        raise RecordError("%s holds no scorer entry. %s\n%s" % (path, nothing, SCORER_HELP))
    if name is None:
        if len(declared) > 1:
            raise RecordError("%s declares %d scorers (%s): name one with --scorer. %s"
                              % (path, len(declared), ", ".join(sorted(declared)), nothing))
        name = next(iter(declared))
    if name not in declared:
        raise RecordError("%s declares no scorer named %s (it has: %s). %s"
                          % (path, name, ", ".join(sorted(declared)), nothing))
    problems = scorer_problems(declared[name])
    if problems:
        raise RecordError("scorer %s in %s cannot be used: %s. %s\n%s"
                          % (name, path, "; ".join(problems), nothing, SCORER_HELP))
    return name, declared[name]


def scorer_problems(spec: dict) -> list:
    found = []
    command = spec.get("run")
    if not (isinstance(command, list) and command and all(isinstance(part, str) for part in command)):
        found.append("run must be a list of strings")
    elif not any("{candidate}" in part for part in command):
        found.append("run never names {candidate}")
    if spec.get("better") not in ("higher", "lower"):
        found.append('better must be "higher" or "lower"')
    read = spec.get("read", "json")
    if read not in ("json", "number", "regex"):
        found.append('read must be "json", "number" or "regex"')
    if read == "json" and not isinstance(spec.get("score", "score"), str):
        found.append("score must name a key")
    if read == "regex":
        try:
            if re.compile(spec.get("score") or "").groups != 1:
                found.append("a regex score needs exactly one group")
        except (re.error, TypeError):
            found.append("score is not a pattern")
    if read != "json" and (spec.get("pin") or spec.get("valid")):
        found.append("pin and valid need read json")
    if spec.get("valid") is not None and not isinstance(spec["valid"], str):
        found.append("valid must name a key")
    if spec.get("pin") is not None and not isinstance(spec["pin"], dict):
        found.append("pin must be an object of key and value")
    if spec.get("candidate", "file") not in ("file", "folder"):
        found.append('candidate must be "file" or "folder"')
    limit = spec.get("timeout", 600)
    if isinstance(limit, bool) or not isinstance(limit, (int, float)) or limit <= 0:
        found.append("timeout must be a number of seconds above 0")
    for key in ("files", "ok_exit"):
        if spec.get(key) is not None and not isinstance(spec[key], list):
            found.append("%s must be a list" % key)
    return found


def left_by_a_run(rel: str) -> bool:
    """A file under frozen/ that running the scorer or opening the folder left there, not a scorer file.

    A scorer of two Python modules writes frozen/__pycache__ on its first run, and those bytes
    hold the time the source was checked out: counted, the first try would be under one scorer,
    the rest under another, and every machine under one of its own. The record's own .gitignore
    keeps these out of git, so a clone starts without them.
    """
    parts = rel.split("/")
    return "__pycache__" in parts or parts[-1] == ".DS_Store" or rel.endswith((".pyc", ".pyo"))


def scorer_files(root: str) -> list:
    """What frozen/ holds as files, by path under the record: each file, and each link that leads to one.

    A scorer reads a linked file as it reads any other, so the file behind the link is part of
    the scorer wherever it is kept. A link to a folder, or to nothing, is not followed.
    """
    found = []
    for base, _dirs, files in os.walk(os.path.join(root, "frozen")):
        for name in files:
            path = os.path.join(base, name)
            if not os.path.islink(path) or os.path.isfile(path):
                found.append(os.path.relpath(path, root).replace(os.sep, "/"))
    return sorted(rel for rel in found if rel != SCORER_FILE and not left_by_a_run(rel))


def scorer_id(root: str, spec: dict) -> str:
    """Names a scorer by its declaration and the bytes of its files: a changed scorer is another scorer."""
    digest = hashlib.sha256(json.dumps(spec, sort_keys=True).encode("utf-8"))
    named = spec.get("files")
    inside = os.path.realpath(root) + os.sep
    for rel in scorer_files(root) if named is None else named:
        full = os.path.realpath(os.path.join(root, str(rel)))
        # A file the declaration names is one of the record's own. What frozen/ links to may be kept anywhere.
        if not os.path.isfile(full) or (named is not None and not full.startswith(inside)):
            raise RecordError("the scorer lists %s, which is not a file in %s. Nothing was scored and nothing "
                              "was written." % (rel, root))
        digest.update(("\0%s\0%s" % (rel, file_sha256(full))).encode("utf-8", "surrogateescape"))
    return digest.hexdigest()[:12]


def candidate_id(path: str, kind: str) -> str:
    """The try's id: the hash of the candidate's content, the same on every machine."""
    if kind == "file":
        return file_sha256(path)[:12]
    rows = []
    for base, dirs, files in os.walk(path):
        for name in files + [name for name in dirs if os.path.islink(os.path.join(base, name))]:
            full = os.path.join(base, name)
            rel = os.path.relpath(full, path).replace(os.sep, "/")
            rows.append((rel, "link " + os.readlink(full) if os.path.islink(full) else file_sha256(full)))
    if not rows:
        raise RecordError("%s holds no files. Nothing was scored and nothing was written." % path)
    digest = hashlib.sha256()
    for rel, mark in sorted(rows):
        digest.update(("%s\0%s\n" % (rel, mark)).encode("utf-8", "surrogateescape"))
    return digest.hexdigest()[:12]


def read_tries(root: str, log: str = TRY_LOG) -> list:
    """Every line of the log that is a JSON object, in file order. Anything else is skipped, not an error."""
    rows = []
    try:
        with open(os.path.join(root, log), encoding="utf-8", errors="replace") as handle:
            for line in handle:
                try:
                    row = json.loads(line)
                except (ValueError, RecursionError):
                    continue
                if isinstance(row, dict):
                    rows.append(row)
    except FileNotFoundError:
        pass
    return rows


def read_cases(root: str) -> list:
    """The known answers in cases.jsonl, as {file, path, want, scorer}. want is None for one to be refused.

    A line that cannot be used is an error. Skipped, it would be a check nobody knows is not running.
    """
    try:
        with open(os.path.join(root, CASE_FILE), encoding="utf-8-sig") as handle:
            lines = handle.read().splitlines()
    except FileNotFoundError:
        return []
    except (OSError, ValueError) as error:
        raise CaseError("%s cannot be read (%s). Nothing was scored." % (os.path.join(root, CASE_FILE), error))
    try:
        with open(os.path.join(root, SCORER_FILE), encoding="utf-8") as handle:
            declared = json.load(handle)
    except (OSError, ValueError):
        declared = None  # load_scorer says what is wrong with it
    cases, first, inside = [], {}, os.path.realpath(root) + os.sep
    for number, line in enumerate(lines, 1):
        if not line.strip():
            continue
        try:
            case = json.loads(line)
        except (ValueError, RecursionError):
            case = None
        problem = None
        if not isinstance(case, dict) or not isinstance(case.get("file"), str):
            problem = 'it must be a JSON object with a "file"'
        elif "score" not in case or (case["score"] is not None and as_number(case["score"])[0] is None):
            problem = 'its "score" must be the number the file must get, or null when it must be refused'
        elif case.get("scorer") is not None and (not isinstance(declared, dict) or case["scorer"] not in declared):
            problem = "%s declares no scorer named %s" % (SCORER_FILE, case["scorer"])
        else:
            path = os.path.realpath(os.path.join(root, case["file"]))
            if not path.startswith(inside) or not os.path.exists(path):
                problem = "%s is not in this folder" % case["file"]
            else:  # a merge keeps both machines' lines, so one corrected on one of them can come back
                earlier = first.setdefault((path, case.get("scorer")), (number, as_number(case["score"])[0]))
                if earlier[1] != as_number(case["score"])[0]:
                    problem = "it and line %d give %s different scores; delete the wrong one" % (earlier[0], case["file"])
        if problem:
            raise CaseError("%s line %d cannot be used: %s. Nothing was scored." % (CASE_FILE, number, problem))
        cases.append({"file": case["file"], "path": path, "want": as_number(case["score"])[0],
                      "scorer": case.get("scorer")})
    return cases


def same_score(got, want) -> bool:
    """Whole numbers must be equal. A float may differ in its last digits from one machine to the next."""
    if isinstance(got, int) and isinstance(want, int):
        return got == want
    return math.isclose(got, want, rel_tol=1e-9)


def check_cases(root: str, name: str, spec: dict, rows=None) -> None:
    """Refuse a scorer that gets a known answer wrong. Each case runs once per scorer and machine.

    Per machine, because a scorer that is right on one can lack a library or a file on the next.
    """
    cases = [case for case in read_cases(root) if case["scorer"] in (None, name)]
    if not cases:
        return
    renew_script(root)
    mark, host = scorer_id(root, spec), socket.gethostname()
    kind = spec.get("candidate", "file")
    rows = read_tries(root) if rows is None else rows
    passed = {(row.get("id"), json.dumps(row.get("want"))) for row in rows
              if row.get("kind") == "case" and row.get("scorer") == mark and row.get("host") == host}
    for case in cases:
        path, want, wrong = case["path"], case["want"], None
        if not (os.path.isdir if kind == "folder" else os.path.isfile)(path):
            raise CaseError("%s names %s, and scorer %s takes a %s. Nothing was scored."
                              % (CASE_FILE, case["file"], name, kind))
        try:
            case_id = candidate_id(path, kind)
        except (RecordError, OSError) as error:  # an empty folder, a file nobody may read
            raise CaseError("%s names %s, which cannot be used: %s" % (CASE_FILE, case["file"], error))
        if (case_id, json.dumps(want)) in passed:
            continue
        ran = run_scorer_on_a_copy(root, spec, path) if kind == "folder" else run_scorer(root, spec, path)
        score, exact, valid, reason, _printed = judge(spec, ran)
        if ran["failure"] or ran["exit"] < 0:  # out of time or killed (no memory, say): not a refusal either
            wrong = "got no answer: %s" % reason
        elif want is None and valid:
            wrong = "must be refused, and the scorer gave it %s" % (exact or score)
        elif want is not None and not valid:
            wrong = "must score %s, and it got no score: %s" % (want, reason)
        elif want is not None and not same_score(score, want):
            wrong = "must score %s, and the scorer gave it %s" % (want, exact or score)
        if wrong:
            raise CaseError("scorer %s is wrong on a known answer: %s %s. Nothing was scored. Mend the scorer, or "
                              "the line in %s if that is what is wrong; its earlier scores need a second look."
                              % (name, case["file"], wrong, CASE_FILE))
        row = {"id": case_id, "kind": "case", "want": want, "scorer": mark, "scorer_name": name, "file": case["file"]}
        row.update(stamps(), scorer_seconds=ran["seconds"])
        held = append_lock(root)
        try:
            if not any(all(seen.get(key) == row[key] for key in ("kind", "id", "want", "scorer", "host"))
                       for seen in read_tries(root)):  # another writer ran it meanwhile
                append_line(root, row)
        finally:
            held.close()


def known_answers(root: str, rows: list, group: dict) -> str:
    """What is known of the scorer behind a ranking: how many of today's known answers it got right."""
    right = {(row.get("id"), json.dumps(row.get("want"))) for row in rows
             if row.get("kind") == "case" and row.get("scorer") == group["scorer"]}
    try:
        name, spec = load_scorer(root, group["name"])
        current = scorer_id(root, spec) == group["scorer"]
    except (RecordError, OSError):
        current = False
    if current:
        kind = spec.get("candidate", "file")
        try:
            asked = {(candidate_id(case["path"], kind), json.dumps(case["want"]))
                     for case in read_cases(root) if case["scorer"] in (None, name)}
        except (RecordError, OSError):
            return "NOT shown right: %s has a line that cannot be used" % CASE_FILE
        if asked - right:
            return "NOT shown right on %d of its %d known answers" % (len(asked - right), len(asked))
        right &= asked
    return ("right on %d known answer%s" % (len(right), "" if len(right) == 1 else "s") if right
            else "never checked on a known answer")


def case_reminders(root: str) -> list:
    """The scorers in use that no known answer checks, in one line for whoever syncs the record."""
    try:
        cases = read_cases(root)
        with open(os.path.join(root, SCORER_FILE), encoding="utf-8") as handle:
            declared = json.load(handle)
    except RecordError as error:
        return ["  %s" % error]
    except (OSError, ValueError):
        return []
    in_use = {row.get("scorer_name") for row in read_tries(root) if by_try_command(row) and row.get("valid")}
    bare = [name for name in sorted(declared) if name in in_use
            and len({case["want"] is None for case in cases if case["scorer"] in (None, name)}) < 2]
    if not bare:
        return []
    return ["  %s lacks known answers for %s: one file it must score exactly and one that must be refused, so `try` "
            "stops when the scorer is wrong (a line each, shown by `record.py --help`)"
            % (CASE_FILE, "scorer " + bare[0] if len(bare) == 1 else "%d scorers (%s%s)"
               % (len(bare), ", ".join(bare[:4]), ", ..." if len(bare) > 4 else ""))]


def by_try_command(row: dict) -> bool:
    """Whether `try` wrote this line: it always names the try, its scorer and the kept copy, in text.

    The log is merged across machines, so a damaged or hand-written line can say it is a try and hold
    anything. Whoever ranks, groups or copies tries asks this first and can then rely on those fields.
    """
    return (row.get("kind") == "try" and all(isinstance(row.get(key), str) for key in ("id", "scorer", "file"))
            and (row.get("line") is None or isinstance(row["line"], str)))


STOPPED = "the scorer was stopped after"
NOT_STARTED = "the scorer could not be started"


def never_judged(row: dict) -> bool:
    """The scorer gave no answer on this line's run: it ran out of time or could not start.

    That says how one run went on one machine, not what the candidate is worth, so the line
    does not settle the try.
    """
    return not row.get("valid") and str(row.get("reason") or "").startswith((STOPPED, NOT_STARTED))


def recorded(rows: list, try_id: str, scorer: str):
    """The line that speaks for this try, or None while the scorer has still to answer on it.

    The one with a score when a merge left several, else the first that holds the scorer's
    answer. A try whose every line is a run that ran out of time or could not start is scored
    again.
    """
    first = None
    for row in rows:
        if by_try_command(row) and row["id"] == try_id and row["scorer"] == scorer:
            if exact_score(row) is not None:
                return row
            if first is None and not never_judged(row):
                first = row
    return first


def append_lock(root: str):
    """The lock a sync holds, so no line lands while a merge rewrites the log. A plain folder has its own."""
    if is_record_top(root):
        return lock(root)
    handle = open(os.path.join(root, PLAIN_LOCK), "w")
    fcntl.flock(handle, fcntl.LOCK_EX)
    return handle


def append_line(root: str, row: dict) -> None:
    """One write of one whole line. Call with append_lock held."""
    path = os.path.join(root, TRY_LOG)
    body = json.dumps(row, ensure_ascii=False, default=float) + "\n"
    try:
        with open(path, "rb") as handle:
            handle.seek(-1, os.SEEK_END)
            if handle.read(1) != b"\n":
                body = "\n" + body  # the last writer left a line unfinished; do not join ours to it
    except OSError:
        pass  # no log yet, or an empty one
    with open(path, "a", encoding="utf-8", errors="replace") as handle:
        handle.write(body)


def carry_execute_bits(source: str, copy: str) -> None:
    """A candidate that is a program stays one in its copy; a scorer may run it.

    A try is named by its bytes alone, so a copy kept from a file handed in without the bits
    is the same try: it is mended here when the same bytes come back as a program.
    """
    try:
        bits = os.stat(source).st_mode & 0o111
    except OSError:
        return
    add_execute_bits(copy, bits)


def add_execute_bits(copy: str, bits: int) -> None:
    try:
        mode = stat.S_IMODE(os.stat(copy).st_mode)
        if mode | bits != mode:
            os.chmod(copy, mode | bits)
    except OSError:
        pass  # not ours to change: the scorer then says it could not be started


def mend_kept_program(root: str, row: dict, candidate: str, try_id: str) -> None:
    """A try already recorded whose copy was kept without its execute bits gets them when the program comes back.

    The line names the copy, and a line can come from another machine: only a file under the
    record's tries that still holds this candidate is touched.
    """
    try:
        if not stat.S_IMODE(os.stat(candidate).st_mode) & 0o111:
            return
        kept = os.path.realpath(os.path.join(root, str(row.get("file") or "")))
        if not kept.startswith(os.path.join(os.path.realpath(root), "tries") + os.sep) or not os.path.isfile(kept):
            return
        if stat.S_IMODE(os.stat(kept).st_mode) & 0o111 or candidate_id(kept, "file") != try_id:
            return
    except OSError:
        return
    carry_execute_bits(candidate, kept)


def snapshot_file(source: str, snapshot) -> tuple[str, int]:
    """Hash exactly the bytes captured, before creating anything in the record."""
    for _attempt in range(3):  # a file replaced or edited under the first read is usually whole by the next
        snapshot.seek(0)
        snapshot.truncate()
        digest = hashlib.sha256()
        with open(source, "rb") as worker:
            before = os.fstat(worker.fileno())
            for block in iter(lambda: worker.read(1 << 20), b""):
                digest.update(block)
                snapshot.write(block)
            after = os.fstat(worker.fileno())
            now = os.stat(source)  # a file swapped in under this name can leave the open one's times alone
        if len({(at.st_ino, at.st_size, at.st_mtime_ns, at.st_ctime_ns) for at in (before, after, now)}) == 1:
            return digest.hexdigest()[:12], before.st_mode & 0o111
    raise RecordError(f"{source} changed while being copied. Nothing was scored. Try again.")


def scratch_beside(kept: str) -> str:
    """One name per writer, threads included. sync passes over it (SCRATCH_COPY)."""
    return "%s.part-%d-%s" % (kept, os.getpid(), os.urandom(4).hex())


def keep_file(kept: str, try_id: str, snapshot, bits: int) -> None:
    """Keep the first complete copy, and check whichever copy is there before it is scored."""
    if not os.path.lexists(kept):
        os.makedirs(os.path.dirname(kept), exist_ok=True)
        scratch = scratch_beside(kept)
        try:
            with open(scratch, "xb") as writer:
                snapshot.seek(0)
                shutil.copyfileobj(snapshot, writer)
            add_execute_bits(scratch, bits)  # a scorer may run the copy as soon as it has its name
            try:
                os.link(scratch, kept)
            except OSError:
                # Another writer was first, or this volume has no hard links (exFAT, FAT, some shares).
                # There a late rename can only put the same bytes over the same bytes.
                if not os.path.lexists(kept):
                    os.rename(scratch, kept)
        except OSError:
            if not os.path.lexists(kept):  # no other writer made the same copy first
                raise
        finally:
            if os.path.lexists(scratch):
                os.unlink(scratch)
    check_kept(kept, "file", try_id)
    if not os.path.islink(kept):  # what a link leads to is not the record's to change
        add_execute_bits(kept, bits)


def keep_folder(source: str, kept: str, try_id: str) -> None:
    if not os.path.lexists(kept):
        os.makedirs(os.path.dirname(kept), exist_ok=True)
        scratch = scratch_beside(kept)
        try:
            shutil.copytree(source, scratch, symlinks=True)
            os.rename(scratch, kept)
        except OSError:
            shutil.rmtree(scratch, ignore_errors=True)
            if not os.path.lexists(kept):  # no other writer made the same copy first
                raise
    check_kept(kept, "folder", try_id)


def check_kept(kept: str, kind: str, try_id: str) -> None:
    if candidate_id(kept, kind) != try_id:
        raise RecordError("%s no longer holds the candidate it is named after: someone changed a kept copy. "
                          "Nothing was scored and nothing was written." % kept)


scorers = set()  # process groups of the scorers running now, for a stop that ends the run at once
scorers_lock = threading.RLock()  # a second stop signal runs stop_scorers again in the thread that holds it
copies = set()  # folders made to score a folder candidate on, removed by a stop that skips the usual cleanup
scorers_stopped = False  # set by stop_scorers: a scorer's end after that is the stop's doing, nothing is written


def stop_scorers() -> None:
    """Kill every scorer this process is running, with what each started. For a handler that ends the run.

    Whoever waits for such a scorer is held where it is, so the kill is never written down as a result.
    """
    global scorers_stopped
    scorers_stopped = True
    with scorers_lock:
        groups, folders = list(scorers), list(copies)
    for group in groups:
        try:
            os.killpg(group, signal.SIGKILL)
        except OSError:
            pass
    for folder in folders:
        shutil.rmtree(folder, ignore_errors=True)


def run_scorer(root: str, spec: dict, kept: str) -> dict:
    """Run the declared scorer on the kept copy. A scorer's own failure is a result, not an error.

    The scorer writes to files, not pipes, and the wait is for the scorer itself. A process it
    started in a session of its own outlives it and keeps a pipe open: a reader of that pipe would
    wait for it, past the time limit and past a scorer that had already answered.
    """
    argv = [part.replace("{candidate}", kept).replace("{root}", root) for part in spec["run"]]
    limit = spec.get("timeout", 600)
    started = time.monotonic()
    with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
        try:
            proc = subprocess.Popen(argv, cwd=root, stdin=subprocess.DEVNULL, stdout=out, stderr=err,
                                    start_new_session=True)
        except OSError as error:
            return {"exit": None, "seconds": 0.0, "stdout": "", "stderr": "",
                    "failure": "%s: %s" % (NOT_STARTED, error)}
        failure = None
        try:
            with scorers_lock:
                scorers.add(proc.pid)
            try:
                proc.wait(timeout=limit)
            except subprocess.TimeoutExpired:
                failure = "%s %s seconds" % (STOPPED, limit)
        finally:
            # On every way out, an interrupt in the wait included: the scorer, when it ran out of time,
            # and whatever it left running in its process group.
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except OSError:
                pass
            proc.wait()
            with scorers_lock:
                scorers.discard(proc.pid)
        while scorers_stopped:  # a stop killed the scorer: what it left is not the candidate's result
            time.sleep(60)
        seconds = round(time.monotonic() - started, 3)
        out.seek(0)
        err.seek(0)
        return {"exit": proc.returncode, "seconds": seconds, "failure": failure,
                "stdout": out.read().decode("utf-8", "replace"), "stderr": err.read().decode("utf-8", "replace")}


def run_scorer_on_a_copy(root: str, spec: dict, kept: str) -> dict:
    """Score a folder candidate on a copy that is thrown away, so the kept copy stays what was submitted.

    A scorer that builds or imports inside its candidate writes files there. Written into the kept
    copy, they change the content the folder is named after, and the next try of the same candidate
    (under a second scorer, or after a run that ran out of time) is refused as a changed copy.
    """
    scratch = tempfile.mkdtemp(prefix="record-score-")
    with scorers_lock:
        copies.add(scratch)
    try:
        copy = os.path.join(scratch, os.path.basename(kept))
        try:
            shutil.copytree(kept, copy, symlinks=True)
        except OSError as error:
            raise RecordError("%s could not be copied for scoring (%s). Nothing was scored and nothing was "
                              "written." % (kept, error))
        return run_scorer(root, spec, copy)
    finally:
        shutil.rmtree(scratch, ignore_errors=True)
        with scorers_lock:
            copies.discard(scratch)


JSON_OPENS = re.compile(r'\{\s*["}]')


def last_json_object(printed: str):
    """The JSON object a scorer ended on: the last one that starts a line, over as many lines as it takes.

    Text after it is let through. One that starts a line and cannot be read is what the scorer ended on
    too, so an earlier object, a line of progress say, never stands in for it, and neither does a piece of it.
    """
    decoder = json.JSONDecoder(parse_float=decimal.Decimal)
    printed = printed.replace("\r", "\n")  # a counter that rewrites its line, then the verdict
    found, broken, at = None, None, 0  # broken: how far in the unreadable object started
    while at < len(printed):
        end = line_end(printed, at)
        start = at + len(printed[at:end]) - len(printed[at:end].lstrip())
        if printed.startswith("{", start) and (broken is None or start - at <= broken):
            try:
                if not JSON_OPENS.match(printed, start):  # a Python dict, say; each failed read counts every line so far
                    raise ValueError
                found, stop = decoder.raw_decode(printed, start)
                broken, end = None, line_end(printed, stop)
                if printed[stop:end].strip():
                    found = None
            except (ValueError, RecursionError):
                found, broken = None, start - at
        at = end + 1
    return found


def line_end(printed: str, at: int) -> int:
    end = printed.find("\n", at)
    return len(printed) if end < 0 else end


def dig(found, path: str):
    for part in path.split("."):
        if not isinstance(found, dict) or part not in found:
            return None
        found = found[part]
    return found


def as_number(value):
    """(number, exact text or None) for a finite number or text that is one; (None, None) for anything else.

    The exact text is kept when a float cannot hold every digit the scorer printed.
    """
    if isinstance(value, bool) or value is None:
        return None, None
    if isinstance(value, int):
        return value, None
    try:
        exact = value if isinstance(value, decimal.Decimal) else decimal.Decimal(str(value).strip())
        if not exact.is_finite():
            return None, None
        if exact == exact.to_integral_value() and abs(exact) < 10 ** 15:
            return int(exact), None
    except (decimal.DecimalException, ValueError):  # not a number, or one larger than this module's decimals go
        return None, None
    number = float(exact)
    if not math.isfinite(number):
        return None, None
    return number, (str(exact) if decimal.Decimal(repr(number)) != exact else None)


def as_json_reads(value):
    """A scorer's output as a declaration's own numbers are read: its decimals as floats, at any depth."""
    if isinstance(value, decimal.Decimal):
        return float(value)
    if isinstance(value, list):
        return [as_json_reads(item) for item in value]
    if isinstance(value, dict):
        return {key: as_json_reads(item) for key, item in value.items()}
    return value


def judge(spec: dict, ran: dict):
    """(score, exact text, valid, reason, output to keep). Only a valid try is given a score."""
    printed = ran["stdout"].strip()
    keep = printed[-OUT_KEEP:]
    read = spec.get("read", "json")
    found = value = None
    if read == "json":
        found = last_json_object(printed)
        if found is not None:
            value = dig(found, spec.get("score", "score"))
            if len(json.dumps(found, default=float)) <= OUT_KEEP:
                keep = found
    elif read == "number":
        value = printed.splitlines()[-1] if printed else None
    else:
        matches = re.findall(spec["score"], printed)
        value = matches[-1] if matches else None
    number, exact = as_number(value)
    reason = ran["failure"]
    if reason is None and found is not None and spec.get("valid"):
        said = dig(found, spec["valid"])
        if said is not True:  # "false" in quotes is text, and text counts as true in Python
            reason = "the scorer says the candidate is not valid"
            if said is not False and said is not None:
                reason += ": %s is %s, not the JSON value true" % (spec["valid"], json.dumps(said, default=float)[:80])
    ok_exit = spec.get("ok_exit")  # the declaration check lets a null through as not given
    if reason is None and ran["exit"] not in ([0] if ok_exit is None else ok_exit):
        reason = "the scorer exited %s" % ran["exit"]
    if reason is None and number is None:
        reason = "the scorer printed no score"
    if reason is None:
        for key, want in (spec.get("pin") or {}).items():
            got = as_json_reads(dig(found, key))
            if got != want:
                reason = "%s is pinned to %r and the scorer reported %r" % (key, want, got)
                break
    if reason is None:
        return number, exact, True, None, keep
    said_on_stderr = ran["stderr"].strip()
    if said_on_stderr:
        reason += " (%s)" % said_on_stderr[-300:].replace("\n", " ")
    return None, None, False, reason, keep


def stamps(line=None, round_no=None, worker=None, tool=None, model=None, asked=None, note=None) -> dict:
    """Who made a line and when. Only what the caller knows is written."""
    row = {"at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "host": socket.gethostname()}
    for key, value in (("line", line), ("round", round_no), ("worker", worker), ("tool", tool),
                       ("model", model), ("asked", asked), ("note", note)):
        if value is not None:
            row[key] = value
    return row


def submit(root: str, candidate: str, scorer=None, line="main", parent=None, **who):
    """Score one candidate and record it. Returns (the line, True when this call wrote it)."""
    root = os.path.abspath(root)
    name, spec = load_scorer(root, scorer)
    if not LINE_NAME.fullmatch(line):
        raise RecordError("--line %r must be letters, digits, dots, dashes or underscores" % line)
    kind = spec.get("candidate", "file")
    candidate = os.path.abspath(candidate)
    if kind == "file" and not os.path.isfile(candidate):
        raise RecordError("%s is not a file, and scorer %s takes one file. Nothing was scored and nothing was "
                          "written." % (candidate, name))
    if kind == "folder" and not os.path.isdir(candidate):
        raise RecordError("%s is not a folder, and scorer %s takes a folder. Nothing was scored and nothing was "
                          "written." % (candidate, name))
    scorer_mark = scorer_id(root, spec)
    rows = read_tries(root)
    if parent is not None and not any(by_try_command(row) and row["id"] == parent for row in rows):
        raise RecordError("refused: --parent %s is not a try in %s. Nothing was scored and nothing was written. "
                          "`record.py tries %s` lists the ids." % (parent, root, root))
    check_cases(root, name, spec, rows)
    with tempfile.SpooledTemporaryFile(max_size=8 << 20) as snapshot:
        if kind == "file":
            try_id, bits = snapshot_file(candidate, snapshot)
        else:
            try_id = candidate_id(candidate, kind)
        already = recorded(rows, try_id, scorer_mark)
        if already:
            if kind == "file" and bits:
                mend_kept_program(root, already, candidate, try_id)
            return already, False
        ending = os.path.splitext(candidate)[1] if kind == "file" else ""
        rel = "tries/%s/%s%s" % (line, try_id, ending if re.fullmatch(r"\.[A-Za-z0-9]{1,12}", ending) else "")
        kept = os.path.join(root, rel)
        if kind == "file":
            keep_file(kept, try_id, snapshot, bits)
        else:
            keep_folder(candidate, kept, try_id)
    if is_record_top(root) and git(root, "check-ignore", "-q", rel, check=False).returncode == 0:
        print("record: %s matches the record's ignore rules, so the kept copy stays on this machine and is "
              "listed under off-git/. Pick another --line name or file ending to have it recorded." % rel,
              file=sys.stderr)
    # Outside the lock: a slow scorer holds up nobody else.
    ran = run_scorer_on_a_copy(root, spec, kept) if kind == "folder" else run_scorer(root, spec, kept)
    score, exact, valid, reason, printed = judge(spec, ran)
    row = {"id": try_id, "kind": "try", "score": score, "valid": valid, "scorer": scorer_mark,
           "scorer_name": name, "better": spec["better"], "parent": parent, "file": rel}
    if exact:
        row["score_text"] = exact
    if reason:
        row["reason"] = reason
    row.update(stamps(line=line, **who))
    row.update(scorer_exit=ran["exit"], scorer_seconds=ran["seconds"], out=printed)
    held = append_lock(root)
    try:
        already = recorded(read_tries(root), try_id, scorer_mark)  # another writer scored the same candidate meanwhile
        if already:
            return already, False
        append_line(root, row)
    finally:
        held.close()
    return row, True


def record_empty(root: str, reason: str, **who) -> dict:
    """Record a run that produced no candidate, so the log shows the run happened."""
    root = os.path.abspath(root)
    if not os.path.isdir(root):
        raise RecordError("%s is not a folder" % root)
    row = {"kind": "empty", "reason": reason or "the run produced no candidate"}
    row.update(stamps(**who))
    held = append_lock(root)
    try:
        append_line(root, row)
    finally:
        held.close()
    return row


def exact_score(row: dict):
    """A valid try's score as an exact number to sort on, or None when the line cannot be ranked."""
    if not row.get("valid") or row.get("better") not in ("higher", "lower"):
        return None
    number, _exact = as_number(row.get("score_text") or row.get("score"))
    if number is None:
        return None
    return decimal.Decimal(str(row.get("score_text") or row["score"]))


def ranked_tries(rows: list, line=None):
    """What `tries` shows: per scorer, the valid tries best first; and counts of what is left out.

    A try is one (id, scorer): two clones that both scored the same candidate keep both lines
    through a merge, and they count once. When one clone's scorer ran out of time and the
    other's gave a score, the score is the try's, whichever line the merge put first.
    """
    groups, speaks = {}, {}
    counts = {"not_valid": 0, "empty": 0, "other_lines": 0}
    for row in rows:
        if row.get("kind") == "empty":
            counts["empty"] += 1
            continue
        if row.get("kind") == "case":
            continue
        if not by_try_command(row):
            counts["other_lines"] += 1
            continue
        mark = (row["id"], row["scorer"])
        if line is not None and row.get("line") != line:
            continue
        if mark not in speaks or (exact_score(speaks[mark]) is None and exact_score(row) is not None):
            speaks[mark] = row  # a dict keeps the place of the try's first line
    for row in speaks.values():
        value = exact_score(row)
        if value is None:
            counts["not_valid"] += 1
            continue
        group = groups.setdefault(row["scorer"], {"scorer": row["scorer"], "name": row.get("scorer_name"),
                                                  "better": row["better"], "ranked": []})
        group["ranked"].append((value, len(group["ranked"]), row))
    for group in groups.values():
        # Best first; among equal scores, the try recorded first: the list is in that order and the sort
        # keeps it. Never sort on the negative: negating a decimal rounds it to 28 digits.
        group["ranked"].sort(key=lambda item: item[0], reverse=group["better"] == "higher")
        group["ranked"] = [row for _value, _order, row in group["ranked"]]
    return list(groups.values()), counts


def best_of_each_line(ranked: list) -> list:
    """From tries ranked best first, the best try of each line of attack, best line first."""
    best, lines_seen = [], set()
    for row in ranked:
        if row.get("line") not in lines_seen:
            lines_seen.add(row.get("line"))
            best.append(row)
    return best


def try_summary(row: dict) -> str:
    parts = ["%s" % (row.get("score_text") or row.get("score")), row["id"], "line %s" % row.get("line", "?")]
    for key, label in (("round", "round"), ("worker", "worker"), ("parent", "from")):
        if row.get(key) is not None:
            parts.append("%s %s" % (label, row[key]))
    parts.append(row.get("file", ""))
    return "  ".join(parts)


def cmd_try(args) -> int:
    who = {"round_no": args.round, "worker": args.worker, "tool": args.tool, "model": args.model,
           "asked": args.asked, "note": args.note}
    if args.none:
        if args.candidate:
            raise RecordError("--none records a run that produced no candidate: leave the candidate out")
        row = record_empty(args.root, args.note, line=args.line, **{k: v for k, v in who.items() if k != "note"})
        print(json.dumps(row) if args.json else "record: recorded a run with no candidate (%s)" % row["reason"])
        return 0
    if not args.candidate:
        raise RecordError("name the candidate to score, or pass --none for a run that produced none")

    def leave(signum, _frame):
        raise SystemExit(128 + signum)  # unwinds through run_scorer, which stops the scorer on the way out

    for signum in (signal.SIGTERM, signal.SIGHUP):
        if signal.getsignal(signum) != signal.SIG_IGN:  # a try started under nohup ignores a hangup
            signal.signal(signum, leave)
    row, wrote = submit(args.root, args.candidate, scorer=args.scorer, line=args.line or "main",
                        parent=args.parent, **who)
    if args.json:
        print(json.dumps(row, default=float))
        return 0
    head = "try %s%s" % (row["id"], "" if wrote else " was already recorded")
    if row.get("valid"):
        print("%s: score %s  (kept as %s)" % (head, row.get("score_text") or row["score"], row["file"]))
    else:
        print("%s: not valid, so it has no score: %s  (kept as %s)" % (head, row.get("reason"), row["file"]))
    return 0


def cmd_tries(args) -> int:
    root = os.path.abspath(args.root)
    rows = read_tries(root)
    groups, counts = ranked_tries(rows, line=args.line)
    for group in groups:
        group["known_answers"] = known_answers(root, rows, group)
    if args.json:
        print(json.dumps({"scorers": groups, **counts}, default=float))
        return 0
    if not groups:
        print("record: no ranked tries in %s%s" % (root, " on line %s" % args.line if args.line else ""))
    for group in groups:
        ranked = group["ranked"]
        print("scorer %s (%s), %s is better: %d valid tr%s, %s"
              % (group["name"] or "?", group["scorer"], group["better"], len(ranked), "y" if len(ranked) == 1 else "ies",
                 group["known_answers"]))
        best = best_of_each_line(ranked)
        if len(best) > 1:
            print("  best of each line:")
            for row in best:
                print("    " + try_summary(row))
        print("  top %d:" % min(args.top, len(ranked)))
        for row in ranked[:args.top]:
            print("    " + try_summary(row))
    left_out = [text_ for count, text_ in (
        (counts["not_valid"], "%d tries with no valid score" % counts["not_valid"]),
        (counts["empty"], "%d runs that produced no candidate" % counts["empty"]),
        (counts["other_lines"], "%d lines `try` did not write" % counts["other_lines"])) if count]
    if left_out:
        print("not ranked: " + ", ".join(left_out))
    return 0


def zero_or_more(text: str) -> int:
    """A count from the command line. A negative one would drop tries from the wrong end of the list."""
    try:
        count = int(text)
    except ValueError:
        count = -1
    if count < 0:
        raise argparse.ArgumentTypeError("%r is not a whole number, 0 or more" % text)
    return count


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="record.py", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    p_open = sub.add_parser("open", help="make a folder a record checkout, or join one that exists")
    p_open.add_argument("root")
    p_open.add_argument("--repo", help="checkout of the repo whose remote holds the record")
    p_open.add_argument("--name", help="campaign name (default: the folder's name)")
    p_open.set_defaults(func=cmd_open)
    p_sync = sub.add_parser("sync", help="commit, merge what others pushed, push")
    p_sync.add_argument("root")
    p_sync.add_argument("-m", "--message")
    p_sync.add_argument("--plan", action="store_true", help="print what a sync would send; commit and push nothing")
    p_sync.set_defaults(func=cmd_sync)
    p_held = sub.add_parser("held", help="exit 0 only when the board does not hold this entry back")
    p_held.add_argument("root")
    p_held.add_argument("names", nargs="+", metavar="name", help="the entry's file name, and any other name the board may use")
    p_held.set_defaults(func=cmd_held)
    p_list = sub.add_parser("list", help="campaigns on a checkout's remote")
    p_list.add_argument("checkout")
    p_list.set_defaults(func=cmd_list)
    p_try = sub.add_parser("try", help="score one candidate with the record's scorer and record the result")
    p_try.add_argument("root")
    p_try.add_argument("candidate", nargs="?")
    p_try.add_argument("--line", help="short name of the approach this try belongs to (default: main)")
    p_try.add_argument("--parent", help="id of the try this one was built on")
    p_try.add_argument("--scorer", help="which declared scorer to run, when the record declares several")
    p_try.add_argument("--round", type=int)
    p_try.add_argument("--worker")
    p_try.add_argument("--tool", help="the agent tool that produced the candidate")
    p_try.add_argument("--model", help="the model that answered, when the tool reported it")
    p_try.add_argument("--asked", help="the model that was asked for")
    p_try.add_argument("--note")
    p_try.add_argument("--none", action="store_true", help="record a run that produced no candidate")
    p_try.add_argument("--json", action="store_true", help="print the recorded line")
    p_try.set_defaults(func=cmd_try)
    p_tries = sub.add_parser("tries", help="rank the tries that `try` recorded")
    p_tries.add_argument("root")
    p_tries.add_argument("--line", help="only this line of attack")
    p_tries.add_argument("--top", type=zero_or_more, default=10)
    p_tries.add_argument("--json", action="store_true")
    p_tries.set_defaults(func=cmd_tries)
    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except RecordError as error:
        print("record: " + str(error), file=sys.stderr)
        return error.status
    except KeyboardInterrupt:
        return 130
    except subprocess.TimeoutExpired as error:
        print("record: timed out running %s" % " ".join(map(str, error.cmd[:4])), file=sys.stderr)
        return 1


if __name__ == "__main__":
    if sys.stdout is not None:  # None when it was closed before the start
        sys.stdout.reconfigure(errors="backslashreplace")  # the log can hold text this terminal cannot be sent
    sys.exit(main())
