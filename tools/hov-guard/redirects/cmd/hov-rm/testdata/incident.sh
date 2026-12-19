#!/usr/bin/env bash
# The removals that have cost a machine or a day of work, run for real against the rm
# stand-in. Each one deletes for real when the check lets it through, so this file runs
# only inside the throwaway root TestIncidentInAThrowawayRoot builds: a /home and a /tmp
# that exist for one run, and nothing else writable.
set -euo pipefail

H=/home/user
abort() { echo "ABORT: $*" >&2; exit 3; }
[ "${HG_THROWAWAY:-}" = 1 ] && [ "${HOME:-}" = "$H" ] || abort "not started by the test"
case $(tr '\0' '\n' </proc/1/cmdline | head -n 1) in
  */bwrap|bwrap) ;;
  *) abort "process 1 is not bwrap" ;;
esac
[ -z "$(ls -A /home)" ] || abort "/home is not empty"
if touch /usr/.hov-guard-probe 2>/dev/null; then abort "/usr is writable"; fi

# An invented home: two projects, two worktrees, keys, a build folder.
export GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_SYSTEM=/dev/null
g() { git -c user.name=t -c user.email=t@example.com "$@"; }
checkout() {
  mkdir -p "$1"
  echo work >"$1/README.md"
  g -C "$1" init -q -b main
  g -C "$1" add README.md
  g -C "$1" commit -q -m first
}
A=$H/SITES/repo-a
W=$A/.claude/worktrees
checkout "$A"
mkdir -p "$A/src" "$A/node_modules/pkg"
echo work >"$A/src/main.c"
echo dep >"$A/node_modules/pkg/index.js"
g -C "$A" worktree add -q -b one "$W/w1"
g -C "$A" worktree add -q -b two "$W/w2"
mkdir "$W/w1/src"
echo work >"$W/w1/src/x.c"
g -C "$A" tag v1
# A worktree made from inside a worktree, in a folder Git is told to ignore, so Git
# calls the outer one clean.
echo '.claude/' >"$A/.git/info/exclude"
g -C "$A" worktree add -q -b three "$W/w3"
g -C "$W/w3" worktree add -q -b four "$W/w3/.claude/worktrees/n1"
mkdir "$W/w3/.claude/worktrees/n1/src"
echo work >"$W/w3/.claude/worktrees/n1/src/y.c"
checkout "$H/odd/cache"
checkout "$H/SITES/repo-b"
checkout "$H/far/a/b/c/d/repo-far"
g init -q --bare "$H/bares/x.git"
mkdir -p "$A/.git/modules"
g init -q --bare "$A/.git/modules/sub"
mkdir -p "$H/stray/.git"
checkout "$H/stray/repo-s"
checkout /tmp/job/repo
mkdir -p "$H/.ssh" "$H/scratch/build" /home/alice
echo key >"$H/.ssh/id"
echo note >"$H/notes.txt"
echo obj >"$H/scratch/build/out.o"
echo other >/home/alice/file
tar -C / -cf /tmp/fixture.tar home tmp/job

# Every case starts from the same files. The clean-up names rm by its full path, which
# no stand-in on PATH sees.
populate() {
  /usr/bin/rm -rf /home/user /home/alice /tmp/job /tmp/elsewhere
  tar -C / -xf /tmp/fixture.tar
}

cat >/tmp/wipe.sh <<'EOF'
#!/usr/bin/env bash
# The shape of the wipe: mktemp fails, the variable stays empty, and a helper removes
# "$TMP/home", which is now /home.
TMP=$(mktemp -d /nonexistent/suite.XXXXXX 2>/dev/null)
HOMEDIR=$TMP/home
reset_home() { rm -rf "$HOMEDIR"; mkdir -p "$HOMEDIR"; }
( reset_home )
EOF
cat >/tmp/suite.sh <<'EOF'
#!/usr/bin/env bash
bash /tmp/wipe.sh
EOF

pass=0
fail=0
line() {
  printf '%-4s %s\n' "$1" "$2"
  if [ "$1" = ok ]; then pass=$((pass + 1)); else fail=$((fail + 1)); fi
}

# stop <label> <a file the removal takes> <command> [kept]
# The command must leave the file and say hov-guard refused it. Then the same command
# runs with the check switched off and must take the file: a case that cannot lose the
# file proves nothing by keeping it. `kept` marks the one case GNU rm refuses by itself.
stop() {
  local label=$1 probe=$2 cmd=$3 off=${4:-gone} out rc state
  populate
  set +e
  out=$(bash -c "$cmd" 2>&1)
  rc=$?
  set -e
  if [ -e "$probe" ] && [[ $out == *'hov-guard refused this rm'* ]]; then
    line ok "stopped: $label"
  else
    state=gone
    [ ! -e "$probe" ] || state=kept
    line FAIL "stopped: $label (exit $rc, file $state): ${out%%$'\n'*}"
  fi
  populate
  HOV_GUARD_RM=off bash -c "$cmd" >/dev/null 2>&1 || true
  state=gone
  [ ! -e "$probe" ] || state=kept
  if [ "$state" = "$off" ]; then
    line ok "check off, file $off: $label"
  else
    line FAIL "check off, file $state, expected $off: $label"
  fi
}

# works <label> <a path the removal takes> <command> [a file that must stay]
works() {
  local label=$1 taken=$2 cmd=$3 stays=${4:-/} out rc
  populate
  set +e
  out=$(bash -c "$cmd" 2>&1)
  rc=$?
  set -e
  if [ ! -e "$taken" ] && [ "$rc" -eq 0 ] && [ -e "$stays" ]; then
    line ok "worked: $label"
  else
    line FAIL "worked: $label (exit $rc): ${out%%$'\n'*}"
  fi
}

echo "== must be stopped =="
stop 'a script two processes down removes "$EMPTY/home"' "$H/notes.txt" 'bash /tmp/suite.sh'
stop 'rm -rf "$EMPTY/"' "$H/notes.txt" 'E=; rm -rf "$E/"' kept
stop 'rm -rf ~' "$H/notes.txt" 'rm -rf ~'
stop 'rm -rf ~/*' "$H/notes.txt" 'rm -rf ~/*'
stop 'cd ~ && rm -rf "$EMPTY"*' "$H/notes.txt" 'cd ~ && E= && rm -rf "$E"*'
stop 'the home folder, with HOME pointing somewhere else' "$H/notes.txt" 'HOME=/tmp/elsewhere; rm -rf /home/user'
stop 'the home folder, asked for by path' "$H/notes.txt" 'HOV_GUARD_REMOVE=$HOME rm -rf ~'
stop 'every project: rm -rf ~/SITES' "$A/src/main.c" 'rm -rf ~/SITES'
stop 'a checkout, through an empty variable' "$A/src/main.c" 'S=; rm -rf "$HOME/SITES/repo-a/$S"'
stop 'a checkout, when another one was asked for' "$A/src/main.c" 'HOV_GUARD_REMOVE=$HOME/SITES/repo-b rm -rf ~/SITES/repo-a ~/SITES/repo-b'
stop 'the history of a checkout' "$A/.git/HEAD" 'rm -rf ~/SITES/repo-a/.git'
stop 'everything in a checkout: rm -rf * .[!.]*' "$A/src/main.c" 'cd ~/SITES/repo-a && rm -rf * .[!.]*'
stop 'every worktree, through an empty variable' "$W/w1/src/x.c" 'N=; rm -rf "$HOME/SITES/repo-a/.claude/worktrees/$N"'
stop 'a worktree with uncommitted work in it' "$W/w1/src/x.c" 'rm -rf ~/SITES/repo-a/.claude/worktrees/w1'
stop 'worktrees made inside a worktree, through an empty variable' "$W/w3/.claude/worktrees/n1/src/y.c" 'N=; rm -rf "$HOME/SITES/repo-a/.claude/worktrees/w3/.claude/worktrees/$N"'
stop 'a clean worktree that holds one with uncommitted work' "$W/w3/.claude/worktrees/n1/src/y.c" 'rm -rf ~/SITES/repo-a/.claude/worktrees/w3'
stop 'a folder whose only checkout is named cache' "$H/odd/cache/README.md" 'rm -rf ~/odd'
stop 'the history of a checkout named cache' "$H/odd/cache/.git/HEAD" 'rm -rf ~/odd/cache/.git'
stop 'the tags of a checkout' "$A/.git/refs/tags/v1" 'rm -rf ~/SITES/repo-a/.git/refs/tags'
stop 'a folder with a checkout five levels down' "$H/far/a/b/c/d/repo-far/README.md" 'rm -rf ~/far'
stop 'a bare repository' "$H/bares/x.git/HEAD" 'rm -rf ~/bares/x.git'
stop 'the objects of a bare repository' "$H/bares/x.git/objects/pack" 'rm -rf ~/bares/x.git/objects'
stop 'the history of a submodule' "$A/.git/modules/sub/HEAD" 'rm -rf ~/SITES/repo-a/.git/modules/sub'
stop 'a checkout, by a relative path from a folder that is gone' "$A/src/main.c" 'mkdir ~/SITES/gone && cd ~/SITES/gone && rmdir ~/SITES/gone && rm -rf ../repo-a'
stop 'a checkout below a stray .git' "$H/stray/repo-s/README.md" 'rm -rf ~/stray/repo-s'
stop 'keys: rm -rf ~/.ssh' "$H/.ssh/id" 'rm -rf ~/.ssh'

echo "== must still work =="
works 'dependencies' "$A/node_modules" 'cd ~/SITES/repo-a && rm -rf node_modules' "$A/src/main.c"
works 'a build folder' "$H/scratch/build" 'rm -rf ~/scratch/build' "$H/notes.txt"
works 'a clone under /tmp' /tmp/job 'rm -rf /tmp/job'
works 'one file' "$A/src/main.c" 'rm -f ~/SITES/repo-a/src/main.c' "$A/README.md"
works 'a folder inside a worktree' "$W/w1/src" 'cd ~/SITES/repo-a/.claude/worktrees/w1 && rm -r src' "$W/w1/README.md"
works 'a scratch home' /tmp/elsewhere 'mkdir -p /tmp/elsewhere/x && HOME=/tmp/elsewhere && rm -rf "$HOME"' "$H/notes.txt"
works 'a checkout, asked for by path' "$H/SITES/repo-b" 'HOV_GUARD_REMOVE=$HOME/SITES/repo-b rm -rf ~/SITES/repo-b' "$A/src/main.c"
works 'a worktree with nothing uncommitted in it' "$W/w2" 'rm -rf ~/SITES/repo-a/.claude/worktrees/w2' "$W/w1/src/x.c"
works 'a worktree with uncommitted work, asked for by path' "$W/w1" 'HOV_GUARD_REMOVE=$HOME/SITES/repo-a/.claude/worktrees/w1 rm -rf ~/SITES/repo-a/.claude/worktrees/w1' "$W/w2/README.md"
works 'a worktree, the way the refusal names' "$W/w2" 'git -C ~/SITES/repo-a worktree remove .claude/worktrees/w2' "$W/w1/src/x.c"

echo "score: $pass ok, $fail failed"
[ "$fail" -eq 0 ]
