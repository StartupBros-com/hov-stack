#!/usr/bin/env bash
# install-hov-guard-rm.sh: build hov-guard's rm and git stand-ins (its cmd/hov-rm and
# cmd/hov-git) and install them under the names `rm` and `git` in a folder of their own, and
# build the command check the bash-all hook asks (cmd/hov-guard, run as `decide --decide`) and
# install it next to that folder, never in it: the folder is a PATH entry. For each cloud tool
# the check names that this machine has, the folder also gets a link of that name to the
# command check, which then judges a call from a script.
#
# The sources are https://github.com/StartupBros-com/hov-guard, in the version that this
# checkout's marketplace card pins: a merged card move is what updates this machine. go checks
# what it downloads against the public checksum database and keeps it, so the network is needed
# once for a version.
#
# The build is reproducible, so the freshly built file is the freshness check: when it
# is byte-for-byte the installed one, nothing is replaced. Go's build cache makes that
# take about a second. Installing the files switches nothing on: a tool shell puts the
# folder on PATH only when HOV_GUARD_RM=on (claude-env.sh), and the hook asks the command
# check only when HOV_GUARD_COMMANDS=on (hooks/PreToolUse/hov-guard.js).
#
# Usage:
#   bash scripts/install-hov-guard-rm.sh [--if-stale|--check] [--best-effort] [--if-wanted]
#                                        [--keep-links] [--dir PATH] [--decide PATH] [--repo PATH]
#                                        [--source PATH] [--go PATH]
set -euo pipefail

MODULE=github.com/StartupBros-com/hov-guard
# cd is used below to turn relative paths into absolute ones; an exported CDPATH would
# send it to another folder.
unset CDPATH

SCRIPT_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
REPO=$(cd "$SCRIPT_DIR/.." && pwd)
DEST=${HOV_GUARD_RM_DIR:-$HOME/.local/lib/hov-guard/bin}
DECIDE=${HOV_GUARD_DECIDE:-}
SRC=
GO_BIN=${GO:-}
MODE=if-stale
BEST_EFFORT=0
IF_WANTED=0
KEEP_LINKS=0

usage() {
  cat <<'EOF'
Usage: install-hov-guard-rm.sh [options]

Options:
  --if-stale     Build, and install each file that differs from the installed one (default)
  --check        Build and compare without installing (exit 0 current, 1 missing or stale)
  --best-effort  Exit 0 with a skipped message when there is no go to build with
  --if-wanted    Do nothing, and say nothing, unless the rm stand-in is installed already or
                 hov-guard is switched on, here or in the overlay's env file
  --keep-links   Leave the link of a cloud tool that is not found: for a caller whose PATH may
                 lack the folder the tool is in
  --dir PATH     Folder that receives `rm` and `git` (default: ~/.local/lib/hov-guard/bin)
  --decide PATH  File the command check is installed as (default: `decide` next to that
                 folder, which is where the hook looks unless HOV_GUARD_DECIDE names another)
  --repo PATH    hov-stack checkout root (default: parent of scripts/)
  --source PATH  Build a checkout of the hov-guard repository instead of the pinned version
  --go PATH      go binary to build with, as a path or a command name (default: go on PATH)
  -h, --help     Show this help
EOF
}

while [ $# -gt 0 ]; do
  case "$1" in
    --if-stale) MODE=if-stale ;;
    --check) MODE=check ;;
    --best-effort) BEST_EFFORT=1 ;;
    --if-wanted) IF_WANTED=1 ;;
    --keep-links) KEEP_LINKS=1 ;;
    --dir|--decide|--repo|--source|--go)
      [ $# -ge 2 ] || { echo "install-hov-guard-rm: $1 requires a path" >&2; exit 2; }
      case "$1" in --dir) DEST=$2 ;; --decide) DECIDE=$2 ;; --repo) REPO=$2 ;; --source) SRC=$2 ;; --go) GO_BIN=$2 ;; esac
      shift ;;
    -h|--help) usage; exit 0 ;;
    *) echo "install-hov-guard-rm: unknown option '$1'" >&2; exit 2 ;;
  esac
  shift
done

# A folder with a colon in its name cannot be a PATH entry, and a relative one would
# name a different folder in every directory a command runs in.
case $DEST in
  ""|[!/]*|*:*) echo "install-hov-guard-rm: --dir must be an absolute path without ':' (got '$DEST')" >&2; exit 2 ;;
esac

DEST=${DEST%/}

# Switched on without its program, the command check refuses what it would have asked it
# about, and to an agent that includes the command that runs this script.
wanted() {
  [ ! -x "$DEST/rm" ] || return 0
  [ "${HOV_GUARD_RM-}" != on ] && [ "${HOV_GUARD_COMMANDS-}" != on ] || return 0
  grep -qsE "^[[:space:]]*(export[[:space:]]+)?HOV_GUARD_(RM|COMMANDS)=[\"']?on[\"']?([[:space:];#]|\$)" \
    "${HOV_STACK_OVERLAY:-${XDG_CONFIG_HOME:-$HOME/.config}/hov-stack}/env"
}
if [ "$IF_WANTED" -eq 1 ] && ! wanted; then exit 0; fi

# Reject bad explicit arguments before making changes. An obstruction at the
# implicit checker location must not prevent a routine stand-in update.
DEFAULT_DECIDE=0
if [ -z "$DECIDE" ]; then
  DEFAULT_DECIDE=1
  DECIDE=$(dirname "$DEST")/decide
fi
# The command check is not a command for a tool shell: inside the PATH folder it would be one.
case $DECIDE in
  [!/]*|*/) echo "install-hov-guard-rm: --decide must be an absolute path to a file (got '$DECIDE')" >&2; exit 2 ;;
esac
# Compare existing folders by identity, not just spelling. Check again after
# creating a missing parent: a symlink or '..' can then resolve to the PATH folder.
check_separate() {
  if [[ $1 == "$DEST" || $1 -ef $DEST ]]; then
    echo "install-hov-guard-rm: --decide must be outside $DEST, which is a PATH entry (got '$DECIDE')" >&2
    exit 2
  fi
}
check_separate "$(dirname "$DECIDE")"

# A directory cannot be replaced by the file, and a PATH entry on this folder would not
# give a command of that name.
check_destination() {
  if [ -d "$1" ]; then
    echo "install-hov-guard-rm: $1 is a directory; move it away and re-run" >&2
    exit 1
  fi
}
check_destination "$DEST/rm"
if [ "$DEFAULT_DECIDE" -eq 0 ]; then check_destination "$DECIDE"; fi

# The build runs from the source folder, so the go binary is settled first: a command
# name is looked up on PATH, a relative path is made absolute, and only a file counts.
go_path() {
  local found=$1
  case $found in
    "") return 0 ;;
    */*) ;;
    *)
      found=$(command -v "$found" 2>/dev/null) || return 0
      case $found in */*) ;; *) return 0 ;; esac ;;
  esac
  [ -f "$found" ] && [ -x "$found" ] || return 0
  case $found in
    /*) printf '%s\n' "$found" ;;
    *) printf '%s/%s\n' "$(cd "$(dirname "$found")" && pwd)" "$(basename "$found")" ;;
  esac
}
SKIPPED='go not on PATH' FAILED='go not found on PATH'
if [ -n "$GO_BIN" ]; then
  # A go that was named and is not there is named, so a mistyped setting does not read
  # as a machine without go.
  SKIPPED="no go binary at $GO_BIN" FAILED=$SKIPPED
  GO_BIN=$(go_path "$GO_BIN")
else
  GO_BIN=$(go_path go)
  [ -n "$GO_BIN" ] || GO_BIN=$(go_path "$HOME/.local/share/mise/shims/go")
fi
if [ -z "$GO_BIN" ]; then
  if [ "$BEST_EFFORT" -eq 1 ]; then
    echo "hov-guard rm: skipped ($SKIPPED)"
    exit 0
  fi
  echo "install-hov-guard-rm: $FAILED" >&2
  exit 1
fi

WORK=$(mktemp -d "${TMPDIR:-/tmp}/hov-guard-rm.XXXXXX") || exit 1
STAGED=""
cleanup() {
  rm -rf "${WORK:?}"
  [ -z "$STAGED" ] || rm -f "$STAGED"
}
trap cleanup EXIT

# No C library, no version-control stamp and no local paths in the file, and a build
# environment of its own (the caller's GOFLAGS, GOOS, GOARCH, GOEXPERIMENT and GOAMD64
# change the bytes): the same sources and Go release give the same bytes whoever runs
# the installer. GOAMD64 exists only on an amd64 host. A session older than the last Go
# upgrade still exports the GOROOT of the release that is gone, and nothing builds with it;
# go finds its own.
BUILD_ENV=(-u GOROOT -u GOTOOLDIR -u GOFLAGS -u GOOS -u GOARCH GOWORK=off GOEXPERIMENT= CGO_ENABLED=0)
case $(uname -m) in x86_64|amd64) BUILD_ENV+=(GOAMD64=v1) ;; esac

# The pinned version, and the folder that go keeps its sources in.
pinned() {
  local version answer
  version=$(python3 -IS -c '
import json, re, sys
cards = [c for c in json.load(open(sys.argv[1]))["plugins"] if c["name"] == "hov-guard"]
if len(cards) != 1 or "/StartupBros-com/hov-guard." not in cards[0]["source"]["url"]: sys.exit(1)
version = cards[0]["metadata"]["version"]
if not re.fullmatch(r"[0-9]+[.][0-9]+[.][0-9]+", version): sys.exit(1)
print(version)' "$REPO/.claude-plugin/marketplace.json" 2>/dev/null) || {
    echo "install-hov-guard-rm: could not install: no hov-guard version in $REPO/.claude-plugin/marketplace.json" >&2
    return 1
  }
  answer=$(cd "$WORK" && env "${BUILD_ENV[@]}" "$GO_BIN" mod download -json "$MODULE@v$version") || {
    echo "install-hov-guard-rm: could not install: hov-guard $version was not downloaded; what was there is unchanged" >&2
    printf '%s' "$answer" | python3 -IS -c 'import json, sys; print(json.load(sys.stdin)["Error"])' >&2 2>/dev/null
    return 1
  }
  printf '%s' "$answer" | python3 -IS -c 'import json, sys; print(json.load(sys.stdin)["Dir"])'
}
if [ -z "$SRC" ]; then SRC=$(pinned) || exit 1; fi
[ -f "$SRC/cmd/hov-rm/main.go" ] || { echo "install-hov-guard-rm: could not install: no hov-guard sources in $SRC" >&2; exit 1; }
# The check knows a call by the names it lists itself.
CLOUD_TOOLS=$(sed -n '/^var cloudTools = /,/^}/p' "$SRC/cmd/hov-guard/cloud.go" | grep -oE '"[a-z0-9-]+": true' | cut -d'"' -f2) ||
  { echo "install-hov-guard-rm: could not install: no list of cloud tools in $SRC" >&2; exit 1; }

build() {
  (cd "$SRC" && env "${BUILD_ENV[@]}" "$GO_BIN" build -trimpath -buildvcs=false -ldflags '-s -w' -o "$1" "$2")
}
build "$WORK/rm" ./cmd/hov-rm

# settle NAME BUILT INSTALLED: say where one file stands and, unless this is a check,
# install it when it differs. Returns 1 when a check finds it missing or stale.
settle() {
  local name=$1 built=$2 installed=$3 folder
  if [ -x "$installed" ] && cmp -s "$built" "$installed"; then
    echo "hov-guard $name: up-to-date ($installed)"
    return 0
  fi
  if [ "$MODE" = check ]; then
    if [ -e "$installed" ]; then
      echo "hov-guard $name: STALE ($installed)"
    else
      echo "hov-guard $name: MISSING ($installed)"
    fi
    return 1
  fi
  # Every step is checked by hand: this function is called as `settle ... || rc=1`,
  # and bash switches errexit off inside a function called that way.
  folder=$(dirname "$installed")
  mkdir -p "$folder" || return 1
  if [ "$name" = decide ]; then check_separate "$folder"; fi
  STAGED=$(mktemp "$folder/.$(basename "$installed").XXXXXX") || return 1
  if ! { cp "$built" "$STAGED" && chmod 0755 "$STAGED" && mv -f "$STAGED" "$installed"; }; then
    rm -f "$STAGED"
    STAGED=""
    echo "install-hov-guard-rm: could not install $installed; what was there is unchanged" >&2
    return 1
  fi
  STAGED=""
  echo "hov-guard $name: installed ($installed)"
}

# link NAME: put the command check in front of a cloud tool. Only where the tool is
# installed: a link on its own would tell a script that the machine has it.
link() {
  local entry entries tool="" installed="$DEST/$1"
  IFS=: read -ra entries <<<"$PATH:$HOME/.local/bin:$HOME/.local/share/mise/shims:/usr/local/bin"
  for entry in "${entries[@]}"; do
    [[ -f $entry/$1 && -x $entry/$1 && ! $entry -ef $DEST ]] || continue
    tool="$entry/$1"
    break
  done
  if [ -e "$installed" ] && [ ! -L "$installed" ]; then
    echo "hov-guard $1: left alone, $installed is not a link this script made" >&2
    return 0
  elif [ -n "$tool" ]; then
    [ ! "$installed" -ef "$DECIDE" ] || return 0
    if [ "$MODE" = check ]; then
      echo "hov-guard $1: MISSING ($installed)"
      return 1
    fi
    ln -sfn "$DECIDE" "$installed" || return 1
    echo "hov-guard $1: installed ($installed)"
  elif [ "$KEEP_LINKS" = 0 ] && [ "$installed" -ef "$DECIDE" ]; then
    if [ "$MODE" = check ]; then
      echo "hov-guard $1: STALE ($installed), the tool is gone"
      return 1
    fi
    rm -f "$installed" || return 1
    echo "hov-guard $1: removed ($installed), the tool is gone"
  fi
}

# The rm stand-in is settled before anything else is built: it is live on its own, and
# another part that does not build must not hold its update back.
rc=0
settle rm "$WORK/rm" "$DEST/rm" || rc=1
if [ -d "$DEST/git" ]; then
  echo "install-hov-guard-rm: $DEST/git is a directory; move it away and re-run" >&2
  rc=1
elif build "$WORK/git" ./cmd/hov-git; then
  settle git "$WORK/git" "$DEST/git" || rc=1
else
  echo "install-hov-guard-rm: the git stand-in did not build; $DEST/git is unchanged" >&2
  rc=1
fi
check_destination "$DECIDE"
if build "$WORK/decide" ./cmd/hov-guard; then
  if settle decide "$WORK/decide" "$DECIDE"; then
    for name in $CLOUD_TOOLS; do link "$name" || rc=1; done
  else
    rc=1
  fi
else
  echo "install-hov-guard-rm: the command check did not build; $DECIDE is unchanged" >&2
  rc=1
fi
exit "$rc"
