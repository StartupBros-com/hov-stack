#!/usr/bin/env bash
# wt-container-hold.test.sh — a Docker container that bind-mounts a worktree holds
# it from wt-sweep (hov-stack#1413).
#
# THE DEFECT THIS GUARDS (the live sweep of 2026-12-14)
#   wt-sweep removed a project's worktree while a Supabase
#   stack started from it bind-mounted its supabase/ files. Container processes run
#   as root in their own mount namespace, so the procfs liveness gate never saw
#   them. The stack ran on the deleted inodes until its next start, when docker
#   re-created each bind source as an empty root-owned directory and Kong exited
#   127. reclaim-sweep has asked docker since 2026-10-25; the worktree removers did
#   not. lib/docker_mounts.py is now the one place both ask.
#
#   Part A pins docker_mounts.py's answers: a bind source at or inside the path
#   holds it, running or exited; a mount of a directory above it, of a sibling
#   sharing its prefix, or a named volume does not; a symlinked spelling of the
#   path still matches; docker not installed or without a daemon is no hold;
#   any other docker failure is "cannot say" (exit 2).
#   Part B runs the real wt-sweep apply: the bind-mounted worktree is kept and
#   named, its unmounted twin in the same repo is removed (so the gate cannot pass
#   by holding everything), a docker that cannot answer keeps both, and no daemon
#   removes both.
#
#   No-claim: docker is a stand-in that ignores the --format it is given, so green
#   does not show the format parses on a real daemon (checked live against 38
#   containers on 2026-12-15, hov-stack#1413). A container whose processes merely
#   cwd into the worktree without a bind mount, and Docker Desktop's translated
#   mount sources, are not covered. wt-done's refusal is pinned in wt-done.test.sh.
#
#   Hermetic: bare origin + repo + worktrees under mktemp, an empty fake Claude
#   home, the repo-route resolver stubbed to a verified empty scan, docker stubbed
#   through WT_DOCKER_BIN. Never touches the operator's tree, remotes, ~/.claude,
#   gh, or the host's docker.
set -uo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
LIB="$HERE/../scripts/lib"
SCRIPT="$HERE/../scripts/wt-sweep.sh"
DM="$LIB/docker_mounts.py"
[ -f "$SCRIPT" ] && [ -f "$DM" ] || { echo "FAIL: cannot find $SCRIPT or $DM"; exit 1; }

TMP="$(mktemp -d)" || exit 1
TMP="$(cd "$TMP" && pwd -P)"
trap 'rm -rf "$TMP"' EXIT
export PYTHONDONTWRITEBYTECODE=1
export GIT_AUTHOR_NAME=t GIT_AUTHOR_EMAIL=t@example.invalid
export GIT_COMMITTER_NAME=t GIT_COMMITTER_EMAIL=t@example.invalid

pass=0; fail=0
ok(){ echo "  ok: $1"; pass=$((pass+1)); }
no(){ echo "  FAIL: $1"; fail=$((fail+1)); }
chk(){ [ "$2" = "$3" ] && ok "$1" || no "$1 (want '$2', got '$3')"; }
has(){ case "$2" in *"$3"*) ok "$1";; *) no "$1 (output lacked '$3')";; esac; }
hasnot(){ case "$2" in *"$3"*) no "$1 (output contained '$3')";; *) ok "$1";; esac; }
kept(){ [ -d "$2" ] && ok "$1" || no "$1 (worktree $2 is gone)"; }
gone(){ [ -d "$2" ] && no "$1 (worktree $2 still there)" || ok "$1"; }

# A stand-in docker CLI. FAKE_DOCKER_MOUNTS names a file of tab-separated
# "container state type source" lines; FAKE_DOCKER_MODE makes `ps` fail as a host
# without a daemon (nodaemon) or without socket access (denied) does, makes
# `inspect` print something other than JSON (garbage), or makes the last container
# vanish between `ps` and `inspect` (vanish, in docker 29's own lowercase wording).
# Three modes answer for the first container only: inspect then dies to SIGKILL
# (killed), exits 1 with nothing on stderr (partial), or exits 0 (short).
cat >"$TMP/docker" <<'PY'
#!/usr/bin/env python3
import json, os, signal, sys
mode = os.environ.get("FAKE_DOCKER_MODE", "")
rows = {}
path = os.environ.get("FAKE_DOCKER_MOUNTS", "")
if path and os.path.exists(path):
    for line in open(path):
        if line.strip():
            name, state, kind, source = line.rstrip("\n").split("\t")
            rows.setdefault(name, (state, []))[1].append({"Type": kind, "Source": source, "Destination": "/m"})
cmd = sys.argv[1] if len(sys.argv) > 1 else ""
if cmd == "ps":
    if mode == "nodaemon":
        sys.exit(print("Cannot connect to the Docker daemon at unix:///var/run/docker.sock. Is the docker daemon running?", file=sys.stderr) or 1)
    if mode == "denied":
        sys.exit(print("permission denied while trying to connect to the Docker daemon socket at unix:///var/run/docker.sock", file=sys.stderr) or 1)
    print("\n".join(rows))
elif cmd == "inspect":
    ids = [a for a in sys.argv[2:] if a in rows]
    if mode == "garbage":
        print("not json"); sys.exit(0)
    gone = ids[-1:] if mode == "vanish" else []
    if mode in ("killed", "partial", "short"):
        ids = ids[:1]
    for i in ids:
        if i not in gone:
            state, mounts = rows[i]
            print(json.dumps({"id": i, "name": "/" + i, "state": state, "mounts": mounts}), flush=True)
    for i in gone:
        print(f"error: no such object: {i}", file=sys.stderr)
    if mode == "killed":
        os.kill(os.getpid(), signal.SIGKILL)
    sys.exit(1 if gone or mode == "partial" else 0)
else:
    sys.exit(2)
PY
chmod +x "$TMP/docker"
mounts(){ # mounts <file> [container state type source]...: writes the mounts file
  local f="$1"; shift; : >"$f"
  while [ $# -ge 4 ]; do printf '%s\t%s\t%s\t%s\n' "$1" "$2" "$3" "$4" >>"$f"; shift 4; done
}
dm(){ FAKE_DOCKER_MOUNTS="$1" python3 "$DM" --docker "$TMP/docker" -- "$2" 2>&1; }

echo "wt-container-hold — a docker bind mount holds a worktree (#1413)"

# Part A: docker_mounts.py's own answers.
P="$TMP/a/wt"; mkdir -p "$P/supabase/templates" "$TMP/a/wt-2" "$TMP/a/links"
ln -s "$P" "$TMP/a/links/wt"
M="$TMP/a/mounts"

mounts "$M" sb_kong running bind "$P/supabase/templates/otp.html" other running bind /var/lib/x
out=$(dm "$M" "$P"); rc=$?
chk "a bind source inside the path holds it: exit 0" 0 "$rc"
chk "and names container, state and source" "sb_kong (running) mounts $P/supabase/templates/otp.html" "$out"

mounts "$M" sb_studio running bind "$P"
out=$(dm "$M" "$P"); rc=$?
chk "a bind of the path itself holds it" 0 "$rc"

mounts "$M" sb_db exited bind "$P/supabase"
out=$(dm "$M" "$P"); rc=$?
chk "an exited container holds it too" 0 "$rc"
has "and says it is exited" "$out" "sb_db (exited)"

mounts "$M" sb_kong running bind "$P/supabase/templates/otp.html"
out=$(dm "$M" "$TMP/a/links/wt"); rc=$?
chk "the path named through a symlink still matches" 0 "$rc"

mounts "$M" up running bind "$TMP/a" sib running bind "$TMP/a/wt-2/x"
out=$(dm "$M" "$P"); rc=$?
chk "a mount above the path, or of a sibling sharing its prefix, does not hold it" 1 "$rc"
chk "and prints nothing" "" "$out"

mounts "$M" vol running volume "$P/supabase"
out=$(dm "$M" "$P"); rc=$?
chk "a named volume is not a bind mount" 1 "$rc"

mounts "$M"
out=$(dm "$M" "$P"); rc=$?
chk "no containers: no hold" 1 "$rc"

mounts "$M" sb_kong running bind "$P/supabase/templates/otp.html"
out=$(FAKE_DOCKER_MODE=nodaemon dm "$M" "$P"); rc=$?
chk "docker without a daemon: no hold" 1 "$rc"
out=$(python3 "$DM" --docker "$TMP/no-such-docker" -- "$P" 2>&1); rc=$?
chk "docker not installed: no hold" 1 "$rc"
out=$(FAKE_DOCKER_MODE=denied dm "$M" "$P"); rc=$?
chk "docker without socket access: cannot say, exit 2" 2 "$rc"
has "and says why" "$out" "permission denied"
out=$(FAKE_DOCKER_MODE=garbage dm "$M" "$P"); rc=$?
chk "inspect output that is not JSON: cannot say, exit 2" 2 "$rc"

mounts "$M" sb_kong running bind "$P/supabase/templates/otp.html" zz_gone running bind /var/lib/y
out=$(FAKE_DOCKER_MODE=vanish dm "$M" "$P"); rc=$?
chk "a container removed between ps and inspect: the rest still answer" 0 "$rc"

# Pro review of #1415 (P1): an inspect that stops early must not read as an
# inventory. Each answers for an unrelated first container and never reaches the
# one that mounts the path.
mounts "$M" other running bind /var/lib/x sb_kong running bind "$P/supabase/templates/otp.html"
out=$(FAKE_DOCKER_MODE=killed dm "$M" "$P"); rc=$?
chk "inspect killed after a partial answer: cannot say, exit 2" 2 "$rc"
out=$(FAKE_DOCKER_MODE=partial dm "$M" "$P"); rc=$?
chk "inspect exits 1 without saying why: cannot say, exit 2" 2 "$rc"
out=$(FAKE_DOCKER_MODE=short dm "$M" "$P"); rc=$?
chk "inspect exits 0 but skips a container ps listed: cannot say, exit 2" 2 "$rc"

# Part B: the real wt-sweep, applied.
cat >"$TMP/scan-ok.py" <<'PY'
#!/usr/bin/env python3
import json
print(json.dumps({"schema": "repo-route-scan.v1", "verified": True, "routes": []}))
PY
chmod +x "$TMP/scan-ok.py"
EMPTY="$TMP/claude-empty"; mkdir -p "$EMPTY" "$TMP/home"

# ROOT=$TMP/$1 holding one repo (origin outside the root) and the worktrees
# $TMP/$1/held and $TMP/$1/free: clean, pushed, and settled a day back so the
# ACTIVE_MIN gate passes. held has supabase/ files a container can mount.
mkfix(){
  local d="$TMP/$1" w
  {
    mkdir -p "$d/repo/supabase"
    git init --bare -q -b main "$d-origin.git"
    git init -q -b main "$d/repo"
    git -C "$d/repo" remote add origin "$d-origin.git"
    echo base >"$d/repo/base.txt"; echo k >"$d/repo/supabase/kong.yml"
    git -C "$d/repo" add -A; git -C "$d/repo" commit -qm base
    git -C "$d/repo" push -q -u origin main
    for w in held free; do
      git -C "$d/repo" worktree add -q "$d/$w" -b "$w" main
      git -C "$d/$w" push -q -u origin "$w"
      touch -d '-1 day' "$d/$w"
    done
  } >/dev/null 2>&1
}
sweep(){ # sweep <root> <mounts file> [FAKE_DOCKER_MODE]
  FAKE_DOCKER_MOUNTS="$2" FAKE_DOCKER_MODE="${3:-}" WT_DOCKER_BIN="$TMP/docker" \
  HOME="$TMP/home" DRY_RUN=0 ROOT="$1" WT_CLAUDE_HOME="$EMPTY" WT_HOLD_CACHE_DIR="$TMP/hold-cache" \
    WT_DONE_BIN="$TMP/no-wt-done" REPO_ROUTE_RESOLVER="$TMP/scan-ok.py" WT_SWEEP_ALLOW_TMP=1 \
    ACTIVE_MIN=120 PUSH=0 bash "$SCRIPT" 2>&1
}

# B1. the bind-mounted worktree is kept and named; its twin is removed
mkfix b1; M="$TMP/b1.mounts"
mounts "$M" sb_kong running bind "$TMP/b1/held/supabase/kong.yml" sb_db exited bind "$TMP/b1/held/supabase"
out=$(sweep "$TMP/b1" "$M")
has "held: the plan names the containers" "$out" \
  "~ skip (bind-mounted by docker container(s): sb_db (exited), sb_kong (running)): held"
kept "held: worktree kept" "$TMP/b1/held"
chk "held: its mounted file is still there" k "$(cat "$TMP/b1/held/supabase/kong.yml" 2>/dev/null)"
gone "free: the unmounted twin is removed" "$TMP/b1/free"
hasnot "free: not held by docker" "$out" "): free"

# B2. a docker that cannot answer keeps both
mkfix b2; M="$TMP/b2.mounts"
mounts "$M" sb_kong running bind "$TMP/b2/held/supabase/kong.yml"
out=$(sweep "$TMP/b2" "$M" denied)
has "denied: the plan says why it keeps them" "$out" "~ skip (docker check unavailable (exit 2"
kept "denied: held kept" "$TMP/b2/held"
kept "denied: free kept" "$TMP/b2/free"

# B3. no daemon: nothing can start against either, both go
mkfix b3; M="$TMP/b3.mounts"
mounts "$M" sb_kong running bind "$TMP/b3/held/supabase/kong.yml"
out=$(sweep "$TMP/b3" "$M" nodaemon)
hasnot "no daemon: no docker skip" "$out" "docker"
gone "no daemon: held removed" "$TMP/b3/held"
gone "no daemon: free removed" "$TMP/b3/free"

# B4. an inspect killed before it reached the mounting container keeps both
mkfix b4; M="$TMP/b4.mounts"
mounts "$M" other running bind /var/lib/x sb_kong running bind "$TMP/b4/held/supabase/kong.yml"
out=$(sweep "$TMP/b4" "$M" killed)
has "killed inspect: the plan says why it keeps them" "$out" "~ skip (docker check unavailable (exit 2"
kept "killed inspect: held kept" "$TMP/b4/held"
chk "killed inspect: its mounted file is still there" k "$(cat "$TMP/b4/held/supabase/kong.yml" 2>/dev/null)"
kept "killed inspect: free kept" "$TMP/b4/free"

echo "wt-container-hold: $pass passed, $fail failed"
[ "$fail" = 0 ] || exit 1
exit 0
