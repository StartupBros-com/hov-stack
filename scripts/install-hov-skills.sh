#!/usr/bin/env bash
# install-hov-skills.sh — idempotent, content-hashed builder/installer for tools/hov-skills.
#
# Hashes Cargo.toml, Cargo.lock, and every src/**/*.rs file plus the installed binary
# so repeated runs skip in milliseconds when up-to-date, and rebuild + atomically
# install ~/.local/bin/hov-skills whenever tools/hov-skills changes or drifts.
#
# Usage:
#   bash scripts/install-hov-skills.sh [--if-stale|--check|--force] [--best-effort]
#                                      [--offline] [--bin PATH] [--state-dir PATH]
#                                      [--repo PATH] [--cargo PATH]
set -euo pipefail

SCRIPT_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
REPO=$(cd "$SCRIPT_DIR/.." && pwd)
BIN=${HOV_SKILLS_BIN:-$HOME/.local/bin/hov-skills}
STATE_DIR=${HOV_SKILLS_STATE_DIR:-${XDG_STATE_HOME:-$HOME/.local/state}/hov-skills}
CARGO_BIN=${CARGO:-}
MODE=if-stale
BEST_EFFORT=0
OFFLINE=0

usage() {
  cat <<'EOF'
Usage: install-hov-skills.sh [options]

Options:
  --if-stale        Build and install only when missing or stale (default)
  --check           Check freshness without building (exit 0 OK, 1 missing/stale)
  --force           Rebuild and install unconditionally
  --best-effort     Exit 0 with a skipped message when cargo is not on PATH
  --offline         Pass --offline to cargo build
  --bin PATH        Install destination (default: ~/.local/bin/hov-skills)
  --state-dir PATH  Stamp directory (default: ~/.local/state/hov-skills)
  --repo PATH       hov-stack checkout root (default: parent of scripts/)
  --cargo PATH      Explicit cargo binary path (overrides PATH)
  -h, --help        Show this help
EOF
}

while [ $# -gt 0 ]; do
  case "$1" in
    --if-stale) MODE=if-stale ;;
    --check) MODE=check ;;
    --force) MODE=force ;;
    --best-effort) BEST_EFFORT=1 ;;
    --offline) OFFLINE=1 ;;
    --bin)
      [ $# -ge 2 ] || { echo "install-hov-skills: --bin requires a path" >&2; exit 2; }
      BIN=$2; shift ;;
    --state-dir)
      [ $# -ge 2 ] || { echo "install-hov-skills: --state-dir requires a path" >&2; exit 2; }
      STATE_DIR=$2; shift ;;
    --repo)
      [ $# -ge 2 ] || { echo "install-hov-skills: --repo requires a path" >&2; exit 2; }
      REPO=$2; shift ;;
    --cargo)
      [ $# -ge 2 ] || { echo "install-hov-skills: --cargo requires a path" >&2; exit 2; }
      CARGO_BIN=$2; shift ;;
    -h|--help) usage; exit 0 ;;
    *) echo "install-hov-skills: unknown option '$1'" >&2; exit 2 ;;
  esac
  shift
done

SRC_DIR="$REPO/tools/hov-skills"
MANIFEST="$SRC_DIR/Cargo.toml"
STAMP="$STATE_DIR/installed.sha256"

if [ ! -f "$MANIFEST" ]; then
  echo "install-hov-skills: manifest not found at $MANIFEST" >&2
  exit 1
fi

hash_stdin() {
  if command -v sha256sum >/dev/null 2>&1; then
    sha256sum | awk '{print $1}'
  elif command -v shasum >/dev/null 2>&1; then
    shasum -a 256 | awk '{print $1}'
  else
    echo "install-hov-skills: neither sha256sum nor shasum found on PATH" >&2
    exit 1
  fi
}

hash_file() {
  hash_stdin < "$1"
}

compute_source_hash() {
  local rel f h
  {
    for rel in Cargo.toml Cargo.lock; do
      f="$SRC_DIR/$rel"
      if [ -f "$f" ]; then
        h=$(hash_file "$f")
        printf '%s  %s\n' "$h" "$rel"
      fi
    done
    if [ -d "$SRC_DIR/src" ]; then
      while IFS= read -r f; do
        [ -n "$f" ] || continue
        rel=${f#"$SRC_DIR/"}
        h=$(hash_file "$f")
        printf '%s  %s\n' "$h" "$rel"
      done < <(find "$SRC_DIR/src" -type f -name '*.rs' | LC_ALL=C sort)
    fi
  } | hash_stdin
}

SRC_HASH=$(compute_source_hash)
SRC_SHORT=${SRC_HASH:0:12}

STAMP_SRC=""
STAMP_BIN=""
if [ -f "$STAMP" ]; then
  STAMP_SRC=$(awk -F= '$1=="source"{print $2; exit}' "$STAMP" 2>/dev/null || true)
  STAMP_BIN=$(awk -F= '$1=="binary"{print $2; exit}' "$STAMP" 2>/dev/null || true)
fi

IS_FRESH=0
if [ -x "$BIN" ] && [ -n "$STAMP_SRC" ] && [ -n "$STAMP_BIN" ] && [ "$STAMP_SRC" = "$SRC_HASH" ]; then
  CUR_BIN_HASH=$(hash_file "$BIN")
  if [ "$CUR_BIN_HASH" = "$STAMP_BIN" ]; then
    IS_FRESH=1
  fi
fi

if [ "$MODE" = check ]; then
  if [ ! -x "$BIN" ]; then
    echo "hov-skills: MISSING ($BIN)"
    exit 1
  elif [ "$IS_FRESH" -eq 1 ]; then
    echo "hov-skills: OK ($BIN, source=$SRC_SHORT)"
    exit 0
  else
    OLD_SHORT=${STAMP_SRC:0:12}
    echo "hov-skills: STALE ($BIN, source=$SRC_SHORT, installed=${OLD_SHORT:-unknown})"
    exit 1
  fi
fi

if [ "$MODE" = if-stale ] && [ "$IS_FRESH" -eq 1 ]; then
  echo "hov-skills: up-to-date ($BIN, source=$SRC_SHORT)"
  exit 0
fi

if [ -z "$CARGO_BIN" ]; then
  if command -v cargo >/dev/null 2>&1; then
    CARGO_BIN=$(command -v cargo)
  elif [ -x "$HOME/.cargo/bin/cargo" ]; then
    CARGO_BIN="$HOME/.cargo/bin/cargo"
  fi
fi

if [ -z "$CARGO_BIN" ] || [ ! -x "$CARGO_BIN" ]; then
  if [ "$BEST_EFFORT" -eq 1 ]; then
    echo "hov-skills: skipped (cargo not on PATH)"
    exit 0
  fi
  echo "install-hov-skills: cargo not found on PATH" >&2
  exit 1
fi

CANON_MANIFEST="$(cd "$(dirname "$MANIFEST")" && pwd -P)/$(basename "$MANIFEST")"
BUILD_ARGS=(build --release --manifest-path "$CANON_MANIFEST" --message-format=json-render-diagnostics)
if [ "$OFFLINE" -eq 1 ]; then
  BUILD_ARGS+=(--offline)
fi

CARGO_OUT=$(mktemp "${TMPDIR:-/tmp}/hov-skills-cargo.XXXXXX") || exit 1
TMP_BIN=""
TMP_STAMP=""
cleanup() {
  rm -f "${CARGO_OUT:-}" "${TMP_BIN:-}" "${TMP_STAMP:-}"
}
trap cleanup EXIT

"$CARGO_BIN" "${BUILD_ARGS[@]}" >"$CARGO_OUT"

BUILT=""
if command -v jq >/dev/null 2>&1; then
  BUILT=$(jq -Rr --arg mp "$CANON_MANIFEST" '
    (try fromjson catch empty)
    | select(.reason == "compiler-artifact"
      and (.target.name == "hov-skills")
      and ((.target.kind // []) | index("bin"))
      and (.executable | type == "string" and length > 0)
      and (.manifest_path == $mp))
    | .executable
  ' "$CARGO_OUT" 2>/dev/null | tail -n 1 || true)
elif command -v python3 >/dev/null 2>&1; then
  BUILT=$(python3 - "$CARGO_OUT" "$CANON_MANIFEST" <<'PY'
import json, os, sys
out_path, want_mp = sys.argv[1], os.path.realpath(sys.argv[2])
found = ""
with open(out_path, encoding="utf-8", errors="replace") as fh:
    for line in fh:
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            obj = json.loads(line)
        except Exception:
            continue
        if obj.get("reason") != "compiler-artifact":
            continue
        target = obj.get("target") or {}
        if target.get("name") != "hov-skills" or "bin" not in (target.get("kind") or []):
            continue
        mp = obj.get("manifest_path") or ""
        exe = obj.get("executable") or ""
        if exe and os.path.realpath(mp) == want_mp:
            found = exe
print(found)
PY
  )
else
  echo "install-hov-skills: jq or python3 is required to read cargo --message-format JSON" >&2
  exit 1
fi

if [ -z "$BUILT" ] || [ ! -x "$BUILT" ]; then
  echo "install-hov-skills: cargo did not report an executable hov-skills artifact for $CANON_MANIFEST" >&2
  exit 1
fi

BIN_DIR=$(dirname "$BIN")
mkdir -p "$BIN_DIR" "$STATE_DIR"

TMP_BIN=$(mktemp "$BIN_DIR/.hov-skills.XXXXXX") || exit 1
cp "$BUILT" "$TMP_BIN"
chmod 0755 "$TMP_BIN"
BIN_HASH=$(hash_file "$TMP_BIN")
mv -f "$TMP_BIN" "$BIN"
TMP_BIN=""

TMP_STAMP=$(mktemp "$STATE_DIR/.installed.sha256.XXXXXX") || exit 1
printf 'source=%s\nbinary=%s\n' "$SRC_HASH" "$BIN_HASH" > "$TMP_STAMP"
mv -f "$TMP_STAMP" "$STAMP"
TMP_STAMP=""

echo "hov-skills: installed ($BIN, source=$SRC_SHORT)"
