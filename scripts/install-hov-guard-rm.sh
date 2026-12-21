#!/usr/bin/env bash
# install-hov-guard-rm.sh: build hov-guard's rm stand-in (tools/hov-guard/redirects/cmd/hov-rm)
# and install it under the name `rm` in a folder of its own.
#
# The build is reproducible, so the freshly built file is the freshness check: when it
# is byte-for-byte the installed one, nothing is replaced. Go's build cache makes that
# take about a second. Installing the file switches nothing on: a tool shell puts the
# folder on PATH only when HOV_GUARD_RM=on (claude-env.sh).
#
# Usage:
#   bash scripts/install-hov-guard-rm.sh [--if-stale|--check] [--best-effort]
#                                        [--dir PATH] [--repo PATH] [--go PATH]
set -euo pipefail
# cd is used below to turn relative paths into absolute ones; an exported CDPATH would
# send it to another folder.
unset CDPATH

SCRIPT_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
REPO=$(cd "$SCRIPT_DIR/.." && pwd)
DEST=${HOV_GUARD_RM_DIR:-$HOME/.local/lib/hov-guard/bin}
GO_BIN=${GO:-}
MODE=if-stale
BEST_EFFORT=0

usage() {
  cat <<'EOF'
Usage: install-hov-guard-rm.sh [options]

Options:
  --if-stale     Build, and install when the result differs from the installed file (default)
  --check        Build and compare without installing (exit 0 current, 1 missing or stale)
  --best-effort  Exit 0 with a skipped message when there is no go to build with
  --dir PATH     Folder that receives the file `rm` (default: ~/.local/lib/hov-guard/bin)
  --repo PATH    hov-stack checkout root (default: parent of scripts/)
  --go PATH      go binary to build with, as a path or a command name (default: go on PATH)
  -h, --help     Show this help
EOF
}

while [ $# -gt 0 ]; do
  case "$1" in
    --if-stale) MODE=if-stale ;;
    --check) MODE=check ;;
    --best-effort) BEST_EFFORT=1 ;;
    --dir|--repo|--go)
      [ $# -ge 2 ] || { echo "install-hov-guard-rm: $1 requires a path" >&2; exit 2; }
      case "$1" in --dir) DEST=$2 ;; --repo) REPO=$2 ;; --go) GO_BIN=$2 ;; esac
      shift ;;
    -h|--help) usage; exit 0 ;;
    *) echo "install-hov-guard-rm: unknown option '$1'" >&2; exit 2 ;;
  esac
  shift
done

SRC="$REPO/tools/hov-guard/redirects"
[ -f "$SRC/cmd/hov-rm/main.go" ] || { echo "install-hov-guard-rm: source not found under $SRC" >&2; exit 1; }
# A folder with a colon in its name cannot be a PATH entry, and a relative one would
# name a different folder in every directory a command runs in.
case $DEST in
  ""|[!/]*|*:*) echo "install-hov-guard-rm: --dir must be an absolute path without ':' (got '$DEST')" >&2; exit 2 ;;
esac

# A directory named rm cannot be replaced by the file, and a PATH entry on this folder
# would not give a command named rm.
if [ -d "$DEST/rm" ]; then
  echo "install-hov-guard-rm: $DEST/rm is a directory; move it away and re-run" >&2
  exit 1
fi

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
# the installer. GOAMD64 exists only on an amd64 host.
BUILD_ENV=(-u GOFLAGS -u GOOS -u GOARCH GOEXPERIMENT= CGO_ENABLED=0)
case $(uname -m) in x86_64|amd64) BUILD_ENV+=(GOAMD64=v1) ;; esac
(cd "$SRC" && env "${BUILD_ENV[@]}" "$GO_BIN" build -trimpath -buildvcs=false -ldflags '-s -w' -o "$WORK/rm" ./cmd/hov-rm)

if [ -x "$DEST/rm" ] && cmp -s "$WORK/rm" "$DEST/rm"; then
  echo "hov-guard rm: up-to-date ($DEST/rm)"
  exit 0
fi
if [ "$MODE" = check ]; then
  if [ -e "$DEST/rm" ]; then
    echo "hov-guard rm: STALE ($DEST/rm)"
  else
    echo "hov-guard rm: MISSING ($DEST/rm)"
  fi
  exit 1
fi

mkdir -p "$DEST"
STAGED=$(mktemp "$DEST/.rm.XXXXXX") || exit 1
cp "$WORK/rm" "$STAGED"
chmod 0755 "$STAGED"
mv -f "$STAGED" "$DEST/rm"
STAGED=""
echo "hov-guard rm: installed ($DEST/rm)"
