#!/usr/bin/env bash
# tests/omp-binary.test.sh: hov-stack's own omp release binary and the omp wrapper (#1297):
# scripts/omp-update.sh, omp/lib/binary.sh, omp/bin/omp, and what bin/hov-omp and omp/link.sh do
# with them.
#
#   - omp-update.sh installs the pinned release from a file:// "release" when its bytes match the
#     pinned sha256 and it reports the pin; --check is then 0, and a second run installs nothing
#   - bytes that do not match, a binary that reports another version, or no sha256 line for this
#     platform: nothing installed, exit 1 (the planted negatives)
#   - a newer pin keeps the release before it and removes older ones
#   - omp_resolve: the pinned binary beats an omp on PATH; without it, the newest installed one at
#     or above the minimum; never the wrapper
#   - the wrapper runs bin/hov-omp on the installed binary (the trusted extension and passthrough
#     arguments reach it); with no hov-stack binary it stops with 127 and the install command
#   - bin/hov-omp refuses an HOV_OMP_BIN that is the wrapper
#   - omp/link.sh links ~/.local/bin/omp to the wrapper only with the binary installed, and leaves a
#     user's own ~/.local/bin/omp alone
#
# Hermetic: no network (curl reads file://), no real omp (the "release" is a shell script), every
# file under one temp dir, and nothing depends on which bun the host has.
set -euo pipefail
ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)
WORK=$(mktemp -d) || exit 1
trap 'rm -rf "$WORK"' EXIT
fail() { echo "FAIL: $*" >&2; exit 1; }
pass=0
ok() { pass=$((pass + 1)); echo "ok $pass - $*"; }

unset XDG_DATA_HOME XDG_CONFIG_HOME HOV_STACK_OVERLAY PI_CONFIG_FILES PI_CODING_AGENT_DIR \
  HOV_ROUTER_KEY HOV_AS HOV_SESSION_ID HOV_OMP_BIN CLAUDE_CODE_PLUGIN_DIRS BUN_INSTALL OMP_OVERLAY_DIR
command -v curl >/dev/null || fail "curl is needed"
command -v python3 >/dev/null || fail "python3 is needed"

. "$ROOT/omp/lib/binary.sh"
PLAT=$(omp_platform)
[ -n "$PLAT" ] || { echo "SKIP: omp ships no release binary for $(uname -s) $(uname -m)"; exit 0; }

H=$WORK/home
REC=$WORK/rec
mkdir -p "$H/.claude" "$REC" "$WORK/rel" "$WORK/pathomp"
export OMP_REC=$REC
# fake_release <dir> <version>: an "omp-<platform>" that answers --version with <version> and
# otherwise records its arguments; prints its sha256.
fake_release() {
  mkdir -p "$1"
  cat >"$1/omp-$PLAT" <<EOF
#!/bin/sh
if [ "\$1" = --version ]; then echo "omp/$2"; exit 0; fi
: > "\$OMP_REC/argv"
for a in "\$@"; do printf '%s\n' "\$a" >> "\$OMP_REC/argv"; done
echo "fake omp $2 ran"
EOF
  chmod +x "$1/omp-$PLAT"
  sha256sum "$1/omp-$PLAT" | awk '{ print $1 }'
}
# pin_file <file> <pin> [<sha256>]: an OMP_VERSION; no sha256 line when the third is absent.
pin_file() {
  { printf 'pin %s\nmin 19.4.10\n' "$2"; [ -z "${3:-}" ] || printf 'sha256 %s %s\n' "$PLAT" "$3"; } >"$1"
}
PATH0=/usr/bin:/bin
# upd <OMP_VERSION> <release dir> [args]: run omp-update.sh; sets rc, writes $WORK/upd.log.
upd() {
  local vf=$1 rel=$2
  shift 2
  rc=0
  HOME=$H PATH=$PATH0 HOV_OMP_VERSION_FILE=$vf OMP_RELEASE_BASE_URL="file://$rel" \
    bash "$ROOT/scripts/omp-update.sh" "$@" >"$WORK/upd.log" 2>&1 || rc=$?
}
DATA=$H/.local/share/hov-stack/omp

# --- install, check, idempotence ----------------------------------------------------------------
sum=$(fake_release "$WORK/rel/a" 19.5.1)
pin_file "$WORK/V-a" 19.5.1 "$sum"
upd "$WORK/V-a" "$WORK/rel/a" --check
[ "$rc" = 1 ] && grep -q "omp 19.5.1 is not installed" "$WORK/upd.log" || { cat "$WORK/upd.log"; fail "--check before an install: exit $rc"; }
upd "$WORK/V-a" "$WORK/rel/a"
[ "$rc" = 0 ] && [ -x "$DATA/19.5.1/omp" ] || { cat "$WORK/upd.log"; fail "install from a matching release: exit $rc"; }
grep -q "omp 19.5.1 installed ($DATA/19.5.1/omp)" "$WORK/upd.log" || { cat "$WORK/upd.log"; fail "install: no installed line"; }
upd "$WORK/V-a" "$WORK/rel/a" --check
[ "$rc" = 0 ] && grep -q "omp 19.5.1 is the pinned release" "$WORK/upd.log" || { cat "$WORK/upd.log"; fail "--check after the install: exit $rc"; }
upd "$WORK/V-a" "$WORK/rel/a"
[ "$rc" = 0 ] && grep -q "already installed" "$WORK/upd.log" || { cat "$WORK/upd.log"; fail "a second run: exit $rc"; }
[ -z "$(find "$DATA" -name '.omp.*')" ] || fail "a staging file was left behind"
ok "install from a release matching the pinned sha256; --check 0; a second run installs nothing"

# --- planted negatives ----------------------------------------------------------------------
H2=$H
H=$WORK/home-neg
DATA=$H/.local/share/hov-stack/omp
pin_file "$WORK/V-bad" 19.5.1 "$(printf '0%.0s' $(seq 64))"
upd "$WORK/V-bad" "$WORK/rel/a"
[ "$rc" = 1 ] && grep -q "sha256 mismatch for omp-$PLAT 19.5.1" "$WORK/upd.log" || { cat "$WORK/upd.log"; fail "a sha256 mismatch: exit $rc"; }
[ ! -e "$DATA/19.5.1/omp" ] && [ -z "$(find "$DATA" -type f 2>/dev/null)" ] || fail "a sha256 mismatch left a file"
sum_w=$(fake_release "$WORK/rel/wrong" 19.9.9)
pin_file "$WORK/V-wrong" 19.5.1 "$sum_w"
upd "$WORK/V-wrong" "$WORK/rel/wrong"
[ "$rc" = 1 ] && grep -q "reports '19.9.9', not 19.5.1; nothing installed" "$WORK/upd.log" || { cat "$WORK/upd.log"; fail "a wrong version: exit $rc"; }
[ ! -e "$DATA/19.5.1/omp" ] || fail "a wrong version was installed"
pin_file "$WORK/V-none" 19.5.1
upd "$WORK/V-none" "$WORK/rel/a"
[ "$rc" = 1 ] && grep -q "pins no sha256 for $PLAT" "$WORK/upd.log" || { cat "$WORK/upd.log"; fail "no sha256 line: exit $rc"; }
ok "a sha256 mismatch, a binary reporting another version, and no pinned sha256 each install nothing"
H=$H2
DATA=$H/.local/share/hov-stack/omp

# --- a newer pin keeps the previous release, removes older ones --------------------------------
sum_b=$(fake_release "$WORK/rel/b" 19.6.0)
pin_file "$WORK/V-b" 19.6.0 "$sum_b"
upd "$WORK/V-b" "$WORK/rel/b"
[ "$rc" = 0 ] && grep -q "kept 19.5.1 for going back" "$WORK/upd.log" || { cat "$WORK/upd.log"; fail "pin 19.6.0: exit $rc"; }
sum_c=$(fake_release "$WORK/rel/c" 19.7.0)
pin_file "$WORK/V-c" 19.7.0 "$sum_c"
upd "$WORK/V-c" "$WORK/rel/c"
[ "$rc" = 0 ] && [ -x "$DATA/19.7.0/omp" ] && [ -x "$DATA/19.6.0/omp" ] && [ ! -e "$DATA/19.5.1" ] \
  || { cat "$WORK/upd.log"; ls -R "$DATA"; fail "pin 19.7.0: the kept set is not 19.7.0 and 19.6.0"; }
ok "a newer pin keeps the release before it and removes older ones"

# --- omp_resolve ----------------------------------------------------------------------------
printf '#!/bin/sh\necho "omp/1.0.0"\n' >"$WORK/pathomp/omp"
chmod +x "$WORK/pathomp/omp"
resolve() { HOME=$H PATH=$1:$PATH0 HOV_OMP_VERSION_FILE=$2 bash -c '. "$0/omp/lib/binary.sh"; omp_resolve; printf "%s %s %s\n" "$OMP_BIN_KIND" "$OMP_BIN" "$OMP_BIN_VERSION"' "$ROOT"; }
[ "$(resolve "$WORK/pathomp" "$WORK/V-c")" = "pinned $DATA/19.7.0/omp 19.7.0" ] || fail "resolve: the pinned binary does not beat an omp on PATH ($(resolve "$WORK/pathomp" "$WORK/V-c"))"
pin_file "$WORK/V-d" 19.8.0 "$sum_c"
[ "$(resolve "$WORK/pathomp" "$WORK/V-d")" = "installed $DATA/19.7.0/omp 19.7.0" ] || fail "resolve: without the pin, not the newest installed ($(resolve "$WORK/pathomp" "$WORK/V-d"))"
mkdir -p "$WORK/wrapdir"
ln -s "$ROOT/omp/bin/omp" "$WORK/wrapdir/omp"
out=$(HOME=$WORK/empty PATH=$WORK/wrapdir:$WORK/pathomp:$PATH0 HOV_OMP_VERSION_FILE=$WORK/V-c bash -c '. "$0/omp/lib/binary.sh"; omp_resolve; echo "$OMP_BIN_KIND $OMP_BIN"' "$ROOT")
[ "$out" = "path $WORK/pathomp/omp" ] || fail "resolve: with no hov-stack binary, the wrapper was not skipped ($out)"
ok "omp_resolve: pinned beats PATH; else the newest installed at or above the minimum; never the wrapper"

# --- the wrapper and bin/hov-omp --------------------------------------------------------------
rc=0
out=$(HOME=$H PATH=$PATH0 HOV_OMP_VERSION_FILE=$WORK/V-c bash "$ROOT/omp/bin/omp" --auto-approve 2>&1) || rc=$?
[ "$rc" = 0 ] && [ "$out" = "fake omp 19.7.0 ran" ] || fail "the wrapper: exit $rc, printed: $out"
grep -qxF -- "--trusted-extension" "$REC/argv" && grep -qxF "$ROOT/omp/extension/index.ts" "$REC/argv" \
  || { cat "$REC/argv"; fail "the wrapper did not run omp through hov-omp (no trusted extension)"; }
grep -qxF -- "--auto-approve" "$REC/argv" || fail "the wrapper did not pass --auto-approve on"
rc=0
out=$(HOME=$H PATH=$PATH0 HOV_OMP_VERSION_FILE=$WORK/V-d bash "$ROOT/omp/bin/omp" -p hi 2>&1) || rc=$?
[ "$rc" = 0 ] && grep -q "running hov-stack's omp 19.7.0; the pinned release 19.8.0 is not installed" <<<"$out" \
  || fail "the wrapper with the pin missing: exit $rc, printed: $out"
rc=0
out=$(HOME=$WORK/empty PATH=$WORK/pathomp:$PATH0 HOV_OMP_VERSION_FILE=$WORK/V-c bash "$ROOT/omp/bin/omp" 2>&1) || rc=$?
[ "$rc" = 127 ] && grep -q "hov-stack's omp is not installed: bash $ROOT/scripts/omp-update.sh" <<<"$out" \
  || fail "the wrapper with no hov-stack binary: exit $rc, printed: $out"
rc=0
out=$(HOME=$H PATH=$PATH0 HOV_OMP_BIN=$WORK/wrapdir/omp bash "$ROOT/bin/hov-omp" 2>&1) || rc=$?
[ "$rc" = 1 ] && grep -q "HOV_OMP_BIN is hov-stack's omp wrapper" <<<"$out" \
  || fail "hov-omp with HOV_OMP_BIN at the wrapper: exit $rc, printed: $out"
ok "the wrapper runs hov-omp on the installed binary; 127 with none; hov-omp refuses the wrapper as its omp"

# --- omp/link.sh and ~/.local/bin/omp ---------------------------------------------------------
L=$WORK/home-link
mkdir -p "$L"
rc=0
HOME=$L PATH=$WORK/pathomp:$PATH0 HOV_OMP_VERSION_FILE=$WORK/V-c bash "$ROOT/omp/link.sh" install >"$WORK/link.log" 2>&1 || rc=$?
[ ! -e "$L/.local/bin/omp" ] || { cat "$WORK/link.log"; fail "link.sh linked the wrapper with no hov-stack binary"; }
mkdir -p "$L/.local/share/hov-stack/omp/19.7.0"
cp "$DATA/19.7.0/omp" "$L/.local/share/hov-stack/omp/19.7.0/omp"
rc=0
HOME=$L PATH=$PATH0 HOV_OMP_VERSION_FILE=$WORK/V-c bash "$ROOT/omp/link.sh" install >"$WORK/link.log" 2>&1 || rc=$?
[ "$rc" = 0 ] && [ "$(readlink "$L/.local/bin/omp")" = "$ROOT/omp/bin/omp" ] || { cat "$WORK/link.log"; fail "link.sh with the binary: exit $rc, ~/.local/bin/omp not the wrapper"; }
grep -q "/hov-omp, ~/.local/bin/omp)" "$WORK/link.log" || { cat "$WORK/link.log"; fail "link.sh summary does not name ~/.local/bin/omp"; }
M=$WORK/home-mine
mkdir -p "$M/.local/bin" "$M/.local/share/hov-stack/omp/19.7.0"
cp "$DATA/19.7.0/omp" "$M/.local/share/hov-stack/omp/19.7.0/omp"
printf '#!/bin/sh\necho mine\n' >"$M/.local/bin/omp"
mine=$(sha256sum <"$M/.local/bin/omp")
HOME=$M PATH=$PATH0 HOV_OMP_VERSION_FILE=$WORK/V-c bash "$ROOT/omp/link.sh" install >"$WORK/mine.log" 2>&1 || true
[ ! -L "$M/.local/bin/omp" ] && [ "$(sha256sum <"$M/.local/bin/omp")" = "$mine" ] || fail "a user's own ~/.local/bin/omp was changed"
grep -q "left alone, not hov-stack's: ~/.local/bin/omp" "$WORK/mine.log" || { cat "$WORK/mine.log"; fail "a user's own ~/.local/bin/omp is not named"; }
ok "link.sh links ~/.local/bin/omp to the wrapper only with the binary, and leaves a user's own file alone"

echo "PASS: omp binary and wrapper ($pass checks)"
