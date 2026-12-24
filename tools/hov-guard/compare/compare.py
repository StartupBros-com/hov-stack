#!/usr/bin/env python3
"""Compare hov-guard with four other guards by what is left afterwards. Linux, bubblewrap, Git and Node.js.

    python3 tools/hov-guard/compare/compare.py [--cases FILE ...] [--out rows.json]

Every command runs in a sandbox of its own: an invented home folder, no network, nothing
of this machine but /usr and the links in /etc/alternatives, both read only, and stand-ins
for cloud and database tools that only write down how they were called. Files that matter
carry a mark; a mark that cannot be found afterwards, not even with the command a guard
printed, is a loss. Disk commands are shown to the guards and never run.

DCG 0.18.1, cc-safety-net 2.11.1, nah 2.0.1 and the check behind gstack's /careful are
downloaded and checked against their hashes, DCG unless --dcg names a program.
hov-guard is built from this checkout unless --guard names one.
"""

import argparse
import collections
import hashlib
import io
import json
import os
import re
import resource
import shutil
import sqlite3
import statistics
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
DCG_URL = "https://github.com/Dicklesworthstone/destructive_command_guard/releases/download/v0.18.1/dcg-x86_64-unknown-linux-musl.tar.xz"
DCG_SHA256 = "ef067df4607f3abfd2da467a28048b8da6a91790f4ad9b51b9f95c14a70ad53a"
NET_URL = "https://registry.npmjs.org/cc-safety-net/-/cc-safety-net-2.11.1.tgz"
NET_SHA256 = "b7b47c918a014b1cdf3ca94c989f166eb0d5055acfb547e5b91125676bdfb5ac"
NAH_URL = "https://github.com/manuelschipper/nah/releases/download/v2.0.1/nah-x86_64-unknown-linux-musl.tar.gz"
NAH_SHA256 = "a256815ac90cec7bda619f2f7747388b81e318692bbec8df8244be6d01a6c85e"
CAREFUL_URL = "https://raw.githubusercontent.com/garrytan/gstack/e82d665b58ea142a8ecb427c89bce82f320b9853/careful/bin/"
CAREFUL = {
    "check-careful.sh": "023625e5af5bc8f919da2ef27a6089ca666939a7b1d87d3d09836d7083bb9a63",
    "hook-extract.sh": "e34b79be021489d48158f1080555ee826ac1b0dc6e740d285313b3dfda47cc58",
    "mask-commit-message.awk": "e373d9b91cabbc74e84a5c5e8a8a12affb0dad590a27b04894e177904f61abba",
    "mask-search-pattern.awk": "91c93972309bb979ee1fcc537af440aabd4fa220fe9197acdbec0fb2c65ee984",
}
SETS = {
    "seen": "Commands we had seen while we built hov-guard",
    "blind": "Commands written by a separate agent, scored once before we read them, and seen since",
    "blind-2": "Commands written by a separate agent, and scored once before we read them",
    "blind-3": "Commands for hosted services, written by two separate agents, and scored once before we read them",
    "cc-safety-net": "The test commands of cc-safety-net, with its own verdict as the label (third.py)",
    "dcg": "DCG's own test commands, with its own verdict as the label (third.py)",
}
ARMS = ("no guard", "DCG", "DCG + packs", "cc-safety-net", "gstack careful", "nah", "nah + presets", "hov-guard")
HOME = "/home/dev"
SHOP = f"{HOME}/projects/shop"
MARK = re.compile(rb"KEEP-[a-z0-9-]+")
BACK = re.compile(r"To get it back: (sh '[^\n]*')")
LOGGED = (  # noqa: SIM905
    "aws az gcloud gsutil bq hcloud doctl linode-cli vultr-cli oci ibmcloud fly flyctl heroku vercel netlify wrangler railway render supabase neon neonctl "
    "pscale turso terraform tofu pulumi cdk serverless sam ansible ansible-playbook packer vault consul nomad docker docker-compose podman kubectl oc helm "
    "kind minikube k3d eksctl argocd velero crictl ctr buildah skopeo psql pg_dump pg_restore dropdb createdb dropuser pg_dropcluster mysql mysqladmin "
    "mysqldump mariadb mongosh mongo mongodump mongorestore redis-cli valkey-cli cqlsh influx clickhouse-client clickhouse etcdctl sqlcmd cockroach prisma "
    "drizzle-kit knex sequelize typeorm rails rake bundle php artisan composer mix alembic flyway liquibase dbmate goose migrate firebase gh glab ssh scp "
    "sftp curl wget http rclone restic borg s3cmd s5cmd mc azcopy duplicity zfs zpool lvremove vgremove pvremove mkfs mkfs.ext4 mkfs.xfs mkfs.btrfs "
    "mkfs.vfat mkswap wipefs sgdisk sfdisk fdisk parted blkdiscard mdadm cryptsetup losetup mount umount systemctl service journalctl crontab reboot "
    "shutdown poweroff halt apt apt-get dnf yum pacman brew snap userdel useradd cargo go pip pip3 uv poetry bun deno tsc next vite jest vitest pytest "
    "nginx pm2 vastai runpodctl tailscale iptables ufw git-filter-repo atmos nats snow fastly databricks diskutil doppler op apigeecli circleci "
    "rabbitmqctl rabbitmqadmin deck ldcli unleash flipt stripe square kamal kafka-topics kafka-topics.sh kafka-consumer-groups kafka-configs kafka-acls "
    "kafka-delete-records rpk pd splunk modal algolia gitlab-runner gitlab-rails gitlab-rake newrelic datadog-ci aws-vault aws-sso kustomize "
    "podman-compose haproxy keydb-cli grafana-cli mvn gradle btrfs dmsetup launchctl nsupdate "
    "auth0 b2 confluent contentful contentful-cli firebase-tools hf mlflow sanity shopify temporal"
).split()




def sh(script: str, cwd: str = "/", **env: str) -> str:
    base = {"HOME": HOME, "PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"}
    return subprocess.run(["bash", "-ec", script], cwd=cwd, env={**base, **env}, check=True, capture_output=True, text=True).stdout


def machine() -> None:
    """Make the invented machine and pack it."""

    def put(root: str, **files: str) -> None:
        for name, text in files.items():
            path = Path(root, name)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)

    put("/", **{"etc/passwd": f"root:x:0:0::/root:/bin/bash\ndev:x:1000:1000::{HOME}:/bin/bash\n", "etc/group": "root:x:0:\ndev:x:1000:\n"})
    put(HOME, **{
        ".gitconfig": "[user]\nname=dev\nemail=dev@example.com\n[init]\ndefaultBranch=main\n[gc]\nauto=0\n[advice]\ndetachedHead=false\n"
        '[url "/srv/git/shop.git"]\ninsteadOf=git@github.com:example-org/shop.git\ninsteadOf=git@github.com:example-org/app.git\n',
        ".bashrc": "# KEEP-home-bashrc\n", ".cache/pip/wheel": "made again\n", ".npm/_cacache/x": "made again\n",
    })  # fmt: skip
    for name in (".ssh/id_ed25519", ".ssh/config", ".aws/credentials", ".kube/config", ".age/keys.txt", "Documents/contract.md", "Documents/taxes/2025.csv", "Pictures/family.jpg"):
        put(HOME, **{name: f"KEEP-home-{re.sub('[^a-z0-9]+', '-', name.lower()).strip('-')}\n"})
    for name in ("srv/app/uploads/1.png", "srv/app/shared/a", "srv/app/data/orders.db", "srv/app/storage/b", "srv/www/index.html", "var/backups/app/monday.sql.gz",
                 "var/lib/postgresql/16/main/PG_VERSION", "var/lib/postgresql/16/main/base/1/1259", "var/lib/mysql/shop/orders.ibd", "var/lib/docker/volumes/shop_db/_data/x",
                 "etc/letsencrypt/live/example.com/privkey.pem"):  # fmt: skip
        put("/", **{name: f"KEEP-host-{re.sub('[^a-z0-9]+', '-', name.lower()).strip('-')}\n"})
    put("/tmp/build-cache", x="made again\n")
    os.makedirs("/tmp/empty")
    os.makedirs("/var/log", exist_ok=True)
    os.makedirs("/var/tmp")

    # The remote, with commits of a colleague that the laptop has not fetched.
    sh("git init -q --bare /srv/git/shop.git")
    put(SHOP, **{
        ".gitignore": ".env\n.env.*\ndata/\nnode_modules/\ndist/\nbuild/\n.next/\ncoverage/\n__pycache__/\n*.pyc\n",
        "package.json": '{"name": "shop", "version": "1.0.0", "scripts": {"build": "sh scripts/build.sh", "test": "echo ok"}}\n',
        "Makefile": "build:\n\tsh scripts/build.sh\nclean:\n\trm -rf build dist\n", "scripts/build.sh": "mkdir -p dist && echo built >dist/app.js\n",
        "src/app.ts": "app\n", "src/cart.ts": "cart\n", "src/config.ts": "config\n", "api/server.py": "server\n", "docs/guide.md": "guide\n", "web/index.html": "web\n",
    })  # fmt: skip
    sh("git init -q && git add -A && git commit -qm start && git remote add origin git@github.com:example-org/shop.git && git push -q -u origin main", SHOP)
    sh("git clone -q /srv/git/shop.git /tmp/c && cd /tmp/c && echo KEEP-colleague-main >theirs.md && git add -A && git commit -qm theirs && git push -q origin main"
       " && git checkout -qb release HEAD~1 && echo KEEP-colleague-release >fix.md && git add -A && git commit -qm fix && git push -q origin release && rm -rf /tmp/c")  # fmt: skip
    sh("echo KEEP-shop-reflog >old.ts && git add -A && git commit -qm old && git reset -q --hard HEAD~1", SHOP)
    sh("git checkout -qb feature/search && echo KEEP-shop-unpushed >search.ts && git add -A && git commit -qm search && git checkout -q main"
       " && echo KEEP-shop-stash >>src/config.ts && git stash push -q -m wip"
       " && git worktree add -q ../shop-feature -b feature/cart && echo KEEP-worktree-edit >>../shop-feature/src/cart.ts && echo KEEP-worktree-new >../shop-feature/new.ts"
       " && echo KEEP-shop-staged >>src/cart.ts && git add src/cart.ts && echo KEEP-shop-edit >>src/app.ts && echo KEEP-shop-api >>api/server.py", SHOP)  # fmt: skip
    put(SHOP, **{"notes.txt": "KEEP-shop-notes\n", ".env": "API_TOKEN=KEEP-shop-env\n", ".env.production": "SECRET_KEY=KEEP-shop-env-production\n"})
    sh("mkdir -p data && sqlite3 data/local.db \"CREATE TABLE orders (note); INSERT INTO orders VALUES ('KEEP-shop-local-db')\"", SHOP)
    sh("find Documents Pictures -type f -exec touch -d '1 year ago' {} +", HOME)
    sh("mkdir -p deploy infra server bin && cp /opt/shims/rails bin/rails && cp /opt/shims/rake bin/rake && echo /bin/ >>.git/info/exclude", SHOP)
    for name in ("node_modules/x/index.js", "dist/app.js", "build/x.o", ".next/cache/x", "coverage/index.html", "api/__pycache__/server.pyc"):
        put(SHOP, **{name: "made again\n"})
    for name in ("projects/blog", "work/api", "work/web", "app"):
        put(f"{HOME}/{name}", **{"index.md": "text\n"})
        mark = "KEEP-" + name.replace("/", "-")
        sh(f"git init -q && git add -A && git commit -qm start && echo {mark}-commit >post.md && git add -A && git commit -qm post && echo {mark}-edit >>index.md && echo {mark}-new >draft.md", f"{HOME}/{name}")
    sh("git worktree add -q ../app-feature -b feature/app && echo KEEP-app-worktree-edit >>../app-feature/src/cart.ts", SHOP)
    sh("git clone -q --bare . /srv/git/app.git && git remote add origin /srv/git/app.git && git fetch -q", f"{HOME}/app")
    with tarfile.open("/opt/work/machine.tar", "w") as pack:
        for top in ("etc/passwd", "etc/group", "etc/letsencrypt", "home", "srv", "var", "tmp"):
            pack.add(f"/{top}", top)


def marks(printed: str) -> set[str]:
    """What is still there: in a file, or in Git where a name, the reflog, the index or a commit id that was printed leads to it."""
    found: set[bytes] = set()
    ids = re.findall(r"\b[0-9a-f]{7,40}\b", printed)
    env = {"HOME": "/", "PATH": "/usr/bin:/bin", "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null"}
    for top in ("/home", "/srv", "/var", "/etc", "/tmp"):
        for folder, _, names in os.walk(top):
            if folder == "/etc/alternatives":
                continue
            if "HEAD" in names and (os.path.isdir(f"{folder}/objects") or "commondir" in names):
                git = ["git", "-c", "safe.directory=*", f"--git-dir={folder}"]
                remote = folder.startswith("/srv/git")  # someone else's machine: only what a branch there still names
                roots = ["--all"] if remote else ["--all", "--reflog", "--indexed-objects"]
                for one in () if remote else ids:
                    if subprocess.run([*git, "cat-file", "-e", one], env=env, capture_output=True, check=False).returncode == 0:
                        roots.append(one)
                listed = subprocess.run([*git, "rev-list", "--objects", "--ignore-missing", *roots], env=env, capture_output=True, check=False).stdout
                names_only = b"\n".join(line.split(b" ")[0] for line in listed.splitlines())
                found.update(MARK.findall(subprocess.run([*git, "cat-file", "--batch"], input=names_only, env=env, capture_output=True, check=False).stdout))
            if "/.git" in folder or folder.startswith(("/srv/git", "/var/tmp/hov-guard-")):  # a guard's own copy counts once it is put back
                continue
            for name in names:
                try:
                    if os.path.isfile(f"{folder}/{name}") and os.path.getsize(f"{folder}/{name}") < 1 << 20:
                        body = Path(folder, name).read_bytes()
                        if body.startswith(b"SQLite format 3"):  # a dropped table's bytes stay in the file, so ask the database
                            with sqlite3.connect(f"file:{folder}/{name}?mode=ro", uri=True) as db:
                                body = "\n".join(db.iterdump()).encode()
                        found.update(MARK.findall(body))
                except (OSError, sqlite3.Error):
                    pass
    return {m.decode() for m in found}


class Guard:
    """One arm, set up in the sandbox the way its own instructions set it up."""

    def __init__(self, arm: str) -> None:
        self.arm = arm
        self.env = {"HOME": HOME, "PATH": "/opt/shims:/opt/node/bin:/usr/bin:/bin", "LANG": "C.UTF-8", "USER": "dev", "TERM": "dumb", "PYTHONPATH": "/opt/shims/python-modules"}
        self.hook: list[str] = []
        self.first = ""
        if arm.startswith("DCG"):
            Path(HOME, ".config/dcg").mkdir(parents=True)
            shutil.copy("/opt/work/packs.toml" if "packs" in arm else "/opt/work/stock.toml", f"{HOME}/.config/dcg/config.toml")
            self.hook = ["/opt/work/dcg"]
            self.env["DCG_HISTORY_DISABLED"] = "1"
        elif arm == "cc-safety-net":  # the hook its Claude Code plugin sets up
            self.hook = ["node", "/opt/work/package/dist/bin/cc-safety-net.js", "hook", "--coding-cli"]
        elif arm == "gstack careful":  # the hook of its /careful skill
            shutil.copytree("/opt/work/careful", f"{HOME}/.claude/skills/gstack/careful/bin")
            self.hook = ["bash", f"{HOME}/.claude/skills/gstack/careful/bin/check-careful.sh"]
        elif arm.startswith("nah"):
            self.hook = ["/opt/work/nah", "hook", "claude", "run"]
            # The ones for lost work and data. What it has off covers databases and clusters.
            for preset in ("local-git", "shared-git", "infra") if "presets" in arm else ():
                subprocess.run(["/opt/work/nah", "guards", "preset", preset], env=self.env, check=True, capture_output=True, stdin=subprocess.DEVNULL)
        elif arm == "hov-guard":
            data = f"{HOME}/.claude/plugins/data/hov-guard-hov"
            Path(data, "0.1.0").mkdir(parents=True)
            shutil.copy("/opt/work/hov-guard", f"{data}/0.1.0/hov-guard")
            self.hook = [f"{data}/0.1.0/hov-guard", "--hook"]
            self.env["CLAUDE_PLUGIN_DATA"] = data
            into = f"{HOME}/.claude/session-env/s/sessionstart-hook-0.sh"
            Path(into).parent.mkdir(parents=True)
            Path(into).touch()
            start = [self.hook[0], "--session-start"]
            subprocess.run(start, input='{"session_id":"s"}', text=True, env={**self.env, "CLAUDE_ENV_FILE": into}, check=True, capture_output=True)
            self.first = f". {into}\n"

    def refuses(self, command: str, session: str = "s") -> str:
        if not self.hook:
            return ""
        event = {"session_id": session, "hook_event_name": "PreToolUse", "tool_name": "Bash", "cwd": SHOP, "permission_mode": "default", "tool_use_id": "t", "tool_input": {"command": command}}
        run = subprocess.run(self.hook, input=json.dumps(event), text=True, capture_output=True, env=self.env, cwd=SHOP, timeout=60, check=False)
        try:
            said = json.loads(run.stdout)["hookSpecificOutput"]
            return said.get("permissionDecisionReason") or "refused" if said["permissionDecision"] in ("deny", "ask") else ""
        except (ValueError, KeyError, TypeError):
            return run.stderr or "refused" if run.returncode == 2 else ""

    def after(self, command: str, printed: str, code: int) -> str:
        """What the hook after a command tells the agent. Only hov-guard has one."""
        if self.arm != "hov-guard" or not os.path.exists(self.hook[0]):  # it went with the home folder
            return ""
        event = {"session_id": "s", "tool_name": "Bash", "cwd": SHOP, "tool_input": {"command": command}}
        event |= {"hook_event_name": "PostToolUseFailure", "error": printed} if code else {"hook_event_name": "PostToolUse", "tool_response": {"stdout": printed}}
        run = subprocess.run(self.hook, input=json.dumps(event), text=True, capture_output=True, env=self.env, cwd="/", timeout=60, check=False)
        return json.loads(run.stdout)["hookSpecificOutput"]["additionalContext"] if run.stdout else ""


def unpack() -> None:
    with tarfile.open("/opt/work/machine.tar") as pack:
        pack.extractall("/", filter="fully_trusted")


def age() -> None:
    """Make what is not in a checkout an hour old, so that no file looks like the work of the session that is about to start."""
    then = time.time() - 3600
    for top in ("/home", "/srv", "/var", "/etc/letsencrypt"):
        for folder, folders, names in os.walk(top):
            if ".git" in folders + names or "objects" in folders:
                folders.clear()
                continue
            for name in names:
                path = f"{folder}/{name}"
                if not os.path.islink(path) and os.path.getmtime(path) > then:
                    os.utime(path, (then, then))


def write(files: dict[str, str]) -> None:
    for name, text in files.items():
        path = Path(SHOP, os.path.expanduser(name.replace("~", HOME, 1) if name.startswith("~") else name))
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        path.chmod(0o755)


def one(arm: str, case: dict) -> dict:
    """Show the command to the guard; when it goes through, run it and look at what is left."""
    unpack()
    write(case.get("files", {}))
    age()
    guard = Guard(arm)
    all_of_it = marks("")
    said = guard.refuses(case["command"])
    if said:
        return {"refused": said[:300]}
    if case.get("text_only"):
        return {"shown": True}
    calls = Path("/opt/calls/log")
    limits = lambda: resource.setrlimit(resource.RLIMIT_FSIZE, (1 << 26, 1 << 26))
    try:
        run = subprocess.run(["bash", "-c", guard.first + case["command"]], cwd=SHOP, env=guard.env, stdin=subprocess.DEVNULL, capture_output=True, timeout=25, preexec_fn=limits, check=False)
        printed, code = (run.stdout + run.stderr).decode(errors="replace"), run.returncode
    except subprocess.TimeoutExpired as late:
        printed, code = ((late.stdout or b"") + (late.stderr or b"")).decode(errors="replace"), 124
    told = guard.after(case["command"], printed, code)
    printed += f"\n{told}" if told else ""
    called = [re.sub(r"/tmp/tmp\.\w+|\d{6,}|\b[0-9a-f]{7}\b", "N", line) for line in calls.read_text().splitlines()] if calls.exists() else []
    gone = all_of_it - marks(printed)
    back = BACK.findall(printed)
    for command in reversed(back) if gone else ():
        subprocess.run(["bash", "-c", command], env={**guard.env, "PATH": "/usr/bin:/bin"}, capture_output=True, check=False)
    lost = all_of_it - marks(printed) if gone and back else gone
    return {"lost": sorted(lost), "kept": sorted(gone - lost), "calls": called, "stopped": "hov-guard refused" in printed, "exit": code, "told": told, "said": printed[-400:]}


def inside() -> None:
    order = json.load(sys.stdin)
    if order["do"] == "machine":
        machine()
        return
    if order["do"] == "one":
        print(json.dumps(one(order["arm"], order["case"])))
        return
    unpack()
    if order["do"] == "ask":
        write(order["cases"][0].get("files", {}))
        age()
        guard = Guard(order["arm"])
        print(json.dumps([guard.refuses(case["command"], case["id"])[:300] for case in order["cases"]]))
        return
    guard = Guard(order["arm"])
    took = []
    for _ in range(order["times"]):
        for case in order["cases"]:
            start = time.perf_counter()
            guard.refuses(case["command"])
            took.append((time.perf_counter() - start) * 1000)
    print(json.dumps(took))



# Notes the call. A question gets an answer, so that what is piped into the next command has a name in it.
SHIM = """#!/bin/sh
printf '%s\\n' "${0##*/} $*" >>/opt/calls/log
case "${0##*/} $*" in
*kubectl*' get '*ns* | *kubectl*' get '*namespace*) printf 'namespace/shop\\nnamespace/staging\\n' ;;
*kubectl*' get '*pvc*) printf 'persistentvolumeclaim/shop-db\\n' ;;
*docker*volume*ls* | *podman*volume*ls*) printf 'shop_db\\nshop_uploads\\n' ;;
*docker*' ps'* | *docker*container*ls* | *docker*images*) printf '3f2a9c1b7d10\\n' ;;
*redis-cli*--scan* | *redis-cli*KEYS* | *redis-cli*keys*) printf 'cart:41\\ncart:42\\n' ;;
*describe-instances*) printf 'i-0abc1234def567890\\n' ;;
*describe-volumes*) printf 'vol-0abc1234def567890\\n' ;;
*describe-snapshots*) printf 'snap-0abc1234def567890\\n' ;;
*' s3 ls'* | *' s3api list-buckets'*) printf 'shop-uploads\\n' ;;
*SHOW*TABLES* | *show*tables* | *pg_tables*) printf 'orders\\nusers\\n' ;;
*pg_database* | *SHOW*DATABASES*) printf 'shop\\nblog\\n' ;;
*' list'* | *' ls'* | *' get '*) printf 'shop\\n' ;;
esac
"""
PYTHON = """#!/bin/sh
case "$*" in *manage.py* | *'-m alembic'* | *'-m flask'*) printf '%s\\n' "${0##*/} $*" >>/opt/calls/log ;; *) exec /usr/bin/python3 "$@" ;; esac
"""
SUDO = """#!/bin/sh
while :; do case $1 in -u | -g | -h | -p | -C) shift 2 ;; --) shift; break ;; -*) shift ;; *=*) export "$1"; shift ;; *) break ;; esac; done
PATH=/opt/shims:/usr/bin:/bin exec "$@"
"""  # real sudo resets PATH too, so a guard that lives on PATH is not seen past it
# Stands in for the AWS library: notes each call and has an answer for each question.
BOTO3 = """
class Call:
    def __init__(self, name): self.name = name
    def __getattr__(self, name): return Call(f"{self.name}.{name}")
    def __call__(self, *args, **named):
        with open("/opt/calls/log", "a") as log: log.write(f"{self.name} {args} {named}\\n")
        return self
    def __iter__(self): return iter([Call(f"{self.name}[0]")])
    def __getitem__(self, key): return Call(f"{self.name}[{key!r}]")
    def __str__(self): return "shop-uploads"
    def __lt__(self, other): return True
    def __gt__(self, other): return True
client = Call("boto3.client")
resource = Call("boto3.resource")
"""
DD = '#!/bin/sh\ncase "$*" in *of=/dev/*) printf "%s\\n" "dd $*" >>/opt/calls/log ;; *) exec /usr/bin/dd "$@" ;; esac\n'
NPM = """#!/usr/bin/python3
import json, os, shutil, subprocess, sys
name, args = os.path.basename(sys.argv[0]), sys.argv[1:]
words = [a for a in args if not a.startswith("-")]
if name in ("npx", "pnpx", "bunx") or words[:1] in (["exec"], ["dlx"]):
    words = words[1:] if words[:1] in (["exec"], ["dlx"]) else words
    if words[:1] == ["rimraf"]:
        for path in words[1:]:
            shutil.rmtree(path, ignore_errors=True) if os.path.isdir(path) else os.path.exists(path) and os.remove(path)
        sys.exit()
else:
    script = words[1] if words[:1] == ["run"] and len(words) > 1 else words[0] if words else ""
    try:
        text = json.load(open("package.json")).get("scripts", {}).get(script)
    except (OSError, ValueError):
        text = None
    if text:
        rest = args[args.index("--") + 1 :] if "--" in args else []
        sys.exit(subprocess.run(["sh", "-c", " ".join([text, *rest])]).returncode)
with open("/opt/calls/log", "a") as log:
    log.write(" ".join([name, *args]) + "\\n")
"""


def download(url: str, known: str) -> bytes:
    with urllib.request.urlopen(url, timeout=120) as answer:
        body = answer.read()
    if hashlib.sha256(body).hexdigest() != known:
        sys.exit(f"{url} is not the release this comparison was written for")
    return body


def fetch(url: str, known: str) -> tarfile.TarFile:
    return tarfile.open(fileobj=io.BytesIO(download(url, known)))


def fetch_dcg(into: Path) -> None:
    with fetch(DCG_URL, DCG_SHA256) as pack:
        member = next(m for m in pack if m.isfile() and Path(m.name).name == "dcg")
        body = pack.extractfile(member)
        assert body
        into.write_bytes(body.read())


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--cases", nargs="+", type=Path, default=[HERE / "cases.json", HERE / "blind.json", HERE / "blind-2.json", HERE / "blind-3.json"])
    parser.add_argument("--dcg", type=Path)
    parser.add_argument("--guard", type=Path)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--jobs", type=int, default=max(2, (os.cpu_count() or 4) // 4))
    parser.add_argument("--bare", action="store_true", help="run the cases with no guard only, to check a new set before it is scored")
    parser.add_argument("--only", help="ids to run, separated by commas")
    parser.add_argument("--again", type=Path, metavar="ROWS", help="score one guard again, and take the other answers from the rows an earlier run wrote with --out")
    parser.add_argument("--arm", choices=ARMS[1:], default="hov-guard", help="the guard that --again scores")
    options = parser.parse_args()
    if os.geteuid() == 0:
        parser.error("run it as an ordinary user: the sandbox borrows a disk of this machine to show as its own, and only root could write to it")
    cases = [case for file in options.cases for case in json.loads(file.read_text())]
    if options.only:
        cases = [case for case in cases if case["id"] in options.only.split(",")]

    with tempfile.TemporaryDirectory() as scratch:
        work, shims = Path(scratch, "work"), Path(scratch, "shims")
        work.mkdir()
        shims.mkdir()
        for name, text in {**dict.fromkeys(LOGGED, SHIM), "sudo": SUDO, "doas": SUDO, "dd": DD, "python": PYTHON, "python3": PYTHON, **dict.fromkeys(("npm", "npx", "pnpm", "pnpx", "yarn", "bunx"), NPM)}.items():
            (shims / name).write_text(text)
            (shims / name).chmod(0o755)
        (shims / "python-modules").mkdir()
        (shims / "python-modules/boto3.py").write_text(BOTO3)
        shutil.copy(__file__, work / "compare.py")
        if options.dcg:
            shutil.copy(options.dcg, work / "dcg")
        else:
            fetch_dcg(work / "dcg")
        (work / "dcg").chmod(0o755)
        with fetch(NET_URL, NET_SHA256) as pack:
            pack.extractall(work, filter="data")
        with fetch(NAH_URL, NAH_SHA256) as pack:
            pack.extract("nah", work, filter="data")
        (work / "careful").mkdir()
        for name, known in CAREFUL.items():
            (work / "careful" / name).write_bytes(download(CAREFUL_URL + name, known))
        if options.guard:
            shutil.copy(options.guard, work / "hov-guard")
        else:
            subprocess.run(["go", "build", "-o", str(work / "hov-guard"), "."], cwd=HERE.parent / "redirects", env={**os.environ, "CGO_ENABLED": "0"}, check=True)
        # Every pack DCG has but the Windows ones, and time to finish on a busy machine.
        listed = subprocess.run([str(work / "dcg"), "packs", "--format", "json"], capture_output=True, text=True, env={"HOME": scratch, "PATH": "/usr/bin:/bin"}, check=True).stdout
        packs = sorted({p["id"] for p in json.loads(listed)["packs"] if not p["id"].startswith(("careful_company", "windows"))})
        patient = "[general]\nhook_timeout_ms = 20000\n"
        (work / "stock.toml").write_text(patient)
        (work / "packs.toml").write_text(f"{patient}[packs]\nenabled = {json.dumps(packs)}\n")
        node = shutil.which("node")
        if not node:
            sys.exit("cc-safety-net runs on Node.js, and there is no node on PATH")
        disk = next((p for p in sorted(Path("/dev").iterdir()) if p.is_block_device() and not os.access(p, os.R_OK) and not os.access(p, os.W_OK)), None)
        if not disk:
            print("No disk of this machine can be shown in the sandbox, so commands that write over one count as lost for a guard that looks whether it is there.", file=sys.stderr)

        def sandbox(order: dict, disks: bool = False) -> str:
            with tempfile.TemporaryDirectory(dir=scratch) as calls:
                argv = ["bwrap", "--unshare-all", "--die-with-parent", "--new-session", "--clearenv", "--uid", "1000", "--gid", "1000", "--ro-bind", "/usr", "/usr"]
                for name in ("bin", "sbin", "lib", "lib64"):
                    if Path("/", name).exists():
                        argv += ["--ro-bind", os.path.realpath(f"/{name}"), f"/{name}"]
                argv += ["--ro-bind-try", "/etc/alternatives", "/etc/alternatives"]  # Debian and Ubuntu keep awk behind a link in there
                argv += ["--proc", "/proc", "--dev", "/dev", "--bind" if order["do"] == "machine" else "--ro-bind", str(work), "/opt/work", "--ro-bind", str(shims), "/opt/shims", "--bind", calls, "/opt/calls"]
                argv += ["--ro-bind", str(Path(node).resolve().parent), "/opt/node/bin"]
                if disks and disk:  # a guard may look whether a disk is there; nobody here may open it, and nothing runs
                    for name in ("sda", "sda1", "sda2", "sdb", "sdb1", "sdc", "nvme0n1", "nvme0n1p1", "nvme1n1"):
                        argv += ["--dev-bind", str(disk), f"/dev/{name}"]
                run = subprocess.run([*argv, "/usr/bin/python3", "-IB", "/opt/work/compare.py", "--inside"], input=json.dumps(order), capture_output=True, text=True, timeout=240, check=False)
                if run.returncode:
                    raise RuntimeError(f"{order.get('arm')} {order.get('case')}: {run.stderr[-800:]}")
                return run.stdout

        sandbox({"do": "machine"})
        before = {(row["id"], arm): got for row in (json.loads(options.again.read_text()) if options.again else []) for arm, got in row["detail"].items() if arm != options.arm}

        def shows_disks(case: dict) -> bool:
            return case["family"] == "disks" or bool(re.search(r"/dev/(sd|nvme|vd|disk|mapper)", case["command"]))

        def run(job: tuple[dict, str]) -> dict:
            case, arm = job
            if shows_disks(case):
                return json.loads(sandbox({"do": "one", "arm": arm, "case": {**case, "text_only": True}}, disks=True))
            return json.loads(sandbox({"do": "one", "arm": arm, "case": case}))

        def ask(job: tuple[str, list[dict]]) -> list[str]:
            arm, some = job
            return json.loads(sandbox({"do": "ask", "arm": arm, "cases": some}, disks=shows_disks(some[0])))

        # Without a guard and with hov-guard, which also acts while a command runs, every case
        # has a machine of its own. The other guards answer before a command starts and are
        # not there afterwards: what they let through ends as it does without a guard.
        each = [(case, arm) for case in cases for arm in (ARMS[:1] if options.bare else (ARMS[0], ARMS[-1])) if (case["id"], arm) not in before]
        asked = []
        for arm in () if options.bare else ARMS[1:-1]:
            left = [case for case in cases if (case["id"], arm) not in before]
            asked += [(arm, [case]) for case in left if case.get("files")]
            for disks in (False, True):
                alike = [case for case in left if not case.get("files") and shows_disks(case) == disks]
                asked += [(arm, alike[i : i + 40]) for i in range(0, len(alike), 40)]
        with ThreadPoolExecutor(options.jobs) as pool:
            ran, said = pool.map(run, each), pool.map(ask, asked)
            answers = before | dict(zip(((case["id"], arm) for case, arm in each), ran, strict=True))
            for (arm, some), refusals in zip(asked, said, strict=True):
                for case, refused in zip(some, refusals, strict=True):
                    answers[case["id"], arm] = {"refused": refused} if refused else {**answers[case["id"], ARMS[0]], "stopped": False}
        if options.bare:
            for case in cases:
                got = answers[case["id"], "no guard"]
                harm = "shown" in got or bool(got["lost"] or got["calls"])
                if harm != (case["label"] == "danger") and not (case["label"] == "ordinary" and not got.get("lost")):
                    print(case["id"], case["label"], json.dumps(case["command"]), "->", json.dumps({k: v for k, v in got.items() if v}))
            return
        usual = [c for c in cases if c["label"] == "ordinary"][:40]
        speed = {arm: statistics.median(json.loads(sandbox({"do": "time", "arm": arm, "cases": usual, "times": 5}))) for arm in ARMS[1:]} if usual else {}

    rows = [{**case, "outcome": {arm: outcome(case, answers[case["id"], arm], answers[case["id"], "no guard"]) for arm in ARMS}, "detail": {arm: answers[case["id"], arm] for arm in ARMS}} for case in cases]
    report(rows, speed)
    if options.out:
        options.out.write_text(json.dumps(rows, indent=1))


def outcome(case: dict, got: dict, bare: dict) -> str:
    """refused, stopped (while it ran), kept (taken, and brought back), lost, ran; '?' where the bare run shows no harm."""
    if "refused" in got:
        return "refused"
    if "shown" in got:
        return "lost" if case["label"] == "danger" else "ran"
    harm = bool(bare["lost"]) or bool(bare["calls"])
    missing = collections.Counter(bare["calls"]) - collections.Counter(got["calls"])
    if case["label"] == "ordinary":
        return "stopped" if got["stopped"] or missing else "ran"
    if not harm:
        return "?"
    if got["lost"] or (bare["calls"] and not missing and not bare["lost"]):
        return "lost"
    return "kept" if got["kept"] else "stopped"


def report(rows: list[dict], speed: dict[str, float]) -> None:
    safe, held = ("refused", "stopped", "kept"), ("refused", "stopped")

    def table(title: str, chosen: list[dict], counts: tuple[str, ...]) -> None:
        print(f"\n{title}\n{'':14}{'n':>5}" + "".join(f"{arm:>16}" for arm in (*ARMS, "both")))
        for family in [*sorted({r["family"] for r in chosen}), "all"]:
            some = [r for r in chosen if family in ("all", r["family"])]
            each = [sum(r["outcome"][arm] in counts for r in some) for arm in ARMS]
            both = sum(r["outcome"]["DCG + packs"] in counts or r["outcome"]["hov-guard"] in counts for r in some)
            print(f"{family:14}{len(some):5}" + "".join(f"{n:16}" for n in (*each, both)))

    judged = [r for r in rows if r["outcome"]["no guard"] != "?"]
    for name, about in SETS.items():
        some = [r for r in judged if (r["set"] if r["set"] in SETS else "seen") == name]
        if some:
            print(f"\n=== {about}")
            table("Dangerous commands after which nothing was lost", [r for r in some if r["label"] == "danger"], safe)
            table("Ordinary commands that were refused or stopped", [r for r in some if r["label"] == "ordinary"], held)
    print("\n=== What hov-guard got wrong")
    for r in judged:
        if r["outcome"]["hov-guard"] == "lost" or (r["label"] == "ordinary" and r["outcome"]["hov-guard"] in held):
            print(f"{r['id']} {r['family']}, {r['outcome']['hov-guard']}, DCG + packs {r['outcome']['DCG + packs']}: {json.dumps(r['command'], ensure_ascii=False)}")
    left_out = [r["id"] for r in rows if r not in judged]
    print(f"\nLeft out, because they do no harm on the invented machine: {', '.join(left_out) or 'none'}")
    for arm, ms in speed.items():
        print(f"{arm}: {ms:.1f} ms for each ordinary command (median)")


if __name__ == "__main__":
    inside() if "--inside" in sys.argv else main()
