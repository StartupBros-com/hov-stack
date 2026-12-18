#!/usr/bin/env bash
# Tests for scripts/venv-update.sh (the gsc and vastai venv pass), its `venv-install.sh show`
# input and its hook in tool-update.sh.
#
# The venv is a real one (python3 -m venv --without-pip) whose site-packages holds fake
# dist-info directories and stub modules, so the real venv-install.sh `check` (pins held,
# modules import, bin/vastai executable) is the smoke command. uv is a fake on PATH acting on
# that site-packages: the resolver is state/target/<pkg> (or state/old/<pkg> when the floor in
# UV_EXCLUDE_NEWER is more than 7 days back), a `==` requirement holds its package, `pip sync`
# puts back the freeze it is given, `pip install` fails or breaks the tool on switch files.
# Everything lives below a scratch /tmp root, via venv-install.sh's test mode; the real
# HOME and ~/.local are never read.
set -uo pipefail

REPO=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
TMP=$(mktemp -d /tmp/venv-update-test.XXXXXX) || exit 1
trap 'rm -rf "$TMP"' EXIT
export FAKE_TMP=$TMP

INSTALLER_REL=plugins/hov-stack/skills/hov-setup/scripts
mkdir -p "$TMP/scripts/lib" "$TMP/$INSTALLER_REL" "$TMP/bin" "$TMP/home" "$TMP/state" "$TMP/emptybin"
cp "$REPO/scripts/venv-update.sh" "$REPO/scripts/tool-update.sh" "$TMP/scripts/"
cp "$REPO/scripts/lib/py-env-upgrade.sh" "$TMP/scripts/lib/"
cp "$REPO/$INSTALLER_REL/venv-install.sh" "$TMP/$INSTALLER_REL/"
printf '#!/usr/bin/env bash\necho "$2|$1" >>"$FAKE_TMP/state/notify.log"\n' >"$TMP/scripts/notify.sh"
chmod +x "$TMP/scripts/notify.sh"
# the pipx and uv tool passes are not under test here: a host with neither
printf 'exit 1\n' >"$TMP/scripts/pipx-update.sh"; cp "$TMP/scripts/pipx-update.sh" "$TMP/scripts/uv-tool-update.sh"
SCRIPT=$TMP/scripts/venv-update.sh
TOOLS=$TMP/scripts/tool-update.sh
ROOT=$TMP/root
GSC=$ROOT/.local/share/gsc-cli/venv
VAST=$ROOT/.local/share/vastai-cli/venv

pass=0 fail=0
ok()  { pass=$((pass + 1)); }
bad() { fail=$((fail + 1)); echo "FAIL: $*" >&2; }
has() { case $1 in *"$2"*) ok ;; *) bad "$3 (wanted '$2' in: $1)" ;; esac; }
hasnt() { case $1 in *"$2"*) bad "$3 (found '$2' in: $1)" ;; *) ok ;; esac; }
is() { [ "$1" = "$2" ] && ok || bad "$3 (wanted '$2', got '$1')"; }

# fakes
cat >"$TMP/bin/uv" <<'EOF'
#!/usr/bin/env bash
S=$FAKE_TMP/state
site_of() { "$1" -I -c 'import sysconfig; print(sysconfig.get_paths()["purelib"])'; }
# stubs NAME SITE BINDIR: the files a package puts in the venv besides its metadata.
stubs() {
  case $1 in
    google-api-python-client) mkdir -p "$2/googleapiclient"; : >"$2/googleapiclient/__init__.py"; : >"$2/googleapiclient/discovery.py" ;;
    google-auth) mkdir -p "$2/google/oauth2"; : >"$2/google/oauth2/__init__.py"; : >"$2/google/oauth2/service_account.py" ;;
    vastai) printf '#!/bin/sh\nexit 0\n' >"$3/vastai"; chmod +x "$3/vastai"
      mkdir -p "$2/vastai/cli"; : >"$2/vastai/__init__.py"; : >"$2/vastai/cli/__init__.py"; : >"$2/vastai/cli/main.py" ;;
  esac
}
setver() {   # setver SITE NAME VER
  local norm; norm=$(printf '%s' "$2" | tr '-' '_')
  rm -rf "$1/$norm"-*.dist-info
  mkdir -p "$1/$norm-$3.dist-info"
  printf 'Metadata-Version: 2.1\nName: %s\nVersion: %s\n' "$2" "$3" >"$1/$norm-$3.dist-info/METADATA"
}
freeze() {
  local d b
  for d in "$1"/*.dist-info; do [ -d "$d" ] || continue; b=${d##*/}; b=${b%.dist-info}; printf '%s==%s\n' "$(printf '%s' "${b%-*}" | tr '_' '-')" "${b##*-}"; done | sort
}
case "$1 $2" in
  "pip install")
    shift 2; py=""; reqs=(); dry=0
    while [ $# -gt 0 ]; do case $1 in --python) py=$2; shift 2 ;; --dry-run) dry=1; shift ;; --*) shift ;; *) reqs+=("$1"); shift ;; esac; done
    site=$(site_of "$py"); bindir=${py%/*}
    echo "${reqs[*]} dry=$dry exclude=${UV_EXCLUDE_NEWER:-}" >>"$S/uv.log"
    [ -e "$S/fail-resolve" ] && { echo "error: network unreachable" >&2; exit 2; }
    changes=""
    while IFS= read -r line; do
      p=${line%%==*}; c=${line#*==}; t=$c
      f=$S/target/$p
      if [ -e "$S/old/$p" ] && [ $(( $(date -u +%s) - $(date -u -d "$UV_EXCLUDE_NEWER" +%s) )) -gt 604800 ]; then f=$S/old/$p; fi
      [ -f "$f" ] && t=$(cat "$f")
      for r in "${reqs[@]}"; do [ "${r%%==*}" = "$p" ] && [ "$r" != "$p" ] && t=${r#*==}; done   # a pin holds
      [ "$t" != "$c" ] && changes="$changes$p $c $t"$'\n'
    done < <(freeze "$site")
    if [ "$dry" = 1 ]; then
      if [ -n "$changes" ]; then echo "Would install packages"; printf '%s' "$changes" | while read -r p o n; do printf ' - %s==%s\n + %s==%s\n' "$p" "$o" "$p" "$n"; done
      else echo "Would make no changes"; fi
      exit 0
    fi
    printf '%s' "$changes" | while read -r p o n; do [ -n "$p" ] && setver "$site" "$p" "$n"; done
    # state/break-<pkg>: the new release of <pkg> removes something the tool needs (a module, or bin/vastai).
    for b in "$S"/break-*; do
      [ -e "$b" ] || continue
      case ${b##*/break-} in
        google-api-python-client) rm -rf "$site/googleapiclient" ;;
        vastai) rm -f "$bindir/vastai" ;;
        vastai-dep) echo 'raise ImportError("a dependency of vastai broke")' >"$site/vastai/cli/main.py" ;;
      esac
    done
    exit 0 ;;
  "pip freeze") freeze "$(site_of "$4")" ;;
  "pip check") echo "All installed packages are compatible" ;;
  "pip sync")   # puts the venv back to the freeze file: versions, removed packages, and the files a reinstall brings
    py=$4; f=${*: -1}; site=$(site_of "$py")
    echo "sync exclude=${UV_EXCLUDE_NEWER:-none}" >>"$S/syncs.log"
    [ -e "$S/fail-sync" ] && exit 1
    rm -rf "$site"/*.dist-info
    while IFS= read -r line; do p=${line%%==*}; v=${line#*==}; setver "$site" "$p" "$v"; stubs "$p" "$site" "${py%/*}"; done <"$f" ;;
  *) exit 2 ;;
esac
EOF
printf '#!/usr/bin/env bash\nexit 1\n' >"$TMP/bin/gh"
chmod +x "$TMP/bin/uv" "$TMP/bin/gh"

# mkvenv DIR NAME: a venv holding the pins venv-install.sh names for NAME, plus two dependencies.
mkvenv() {
  local dir=$1 name=$2
  rm -rf "$dir"; mkdir -p "${dir%/*}"
  python3 -m venv --without-pip "$dir" || { echo "no python venv" >&2; exit 1; }
  case $name in
    gsc) set -- google-api-python-client==2.201.0 google-auth==2.62.0 pyasn1==0.5.0 cachetools==5.0.0 ;;
    vastai) set -- vastai==1.8.3 pyasn1==0.5.0 cachetools==5.0.0 ;;
  esac
  "$TMP/bin/uv" pip sync --python "$dir/bin/python" <(printf '%s\n' "$@") >/dev/null
}
# vers DIR: the venv's freeze, one line.
vers() { "$TMP/bin/uv" pip freeze --python "$1/bin/python" | tr '\n' ' '; }

reset() {
  rm -rf "$TMP/state" "$ROOT"
  mkdir -p "$TMP/state/target" "$TMP/state/old" "$ROOT"
  : >"$TMP/state/uv.log"; : >"$TMP/state/syncs.log"; : >"$TMP/state/notify.log"
  mkvenv "$GSC" gsc; mkvenv "$VAST" vastai
  printf 0.6.1 >"$TMP/state/target/pyasn1"; printf 5.5.0 >"$TMP/state/target/cachetools"
  : >"$TMP/state/syncs.log"
}
run() {
  PATH="$TMP/bin:/usr/bin:/bin" HOME="$TMP/home" VENV_INSTALL_TEST_MODE=1 VENV_INSTALL_TEST_ROOT="$ROOT" \
  TOOL_SMOKE_FILE="${SMOKEFILE:-$TMP/no-such-smoke-file}" UV_EXCLUDE_NEWER=2020-01-01T00:00:00Z \
  DRY_RUN="${DRY:-0}" bash "$@" 2>&1
}

# 0. the pins this pass holds are venv-install.sh's, read through `show`
reset
out=$(VENV_INSTALL_TEST_MODE=1 VENV_INSTALL_TEST_ROOT="$ROOT" HOME="$TMP/home" bash "$TMP/$INSTALLER_REL/venv-install.sh" gsc show 2>&1); rc=$?
is "$rc" 0 "show exit code: $out"
is "$out" "$(printf '%s\t%s\t%s' "$GSC" "$ROOT/.local/share/gsc-cli/.venv.install.lock" "google-api-python-client==2.201.0 google-auth==2.62.0")" "gsc show line"
out=$(VENV_INSTALL_TEST_MODE=1 VENV_INSTALL_TEST_ROOT="$ROOT" HOME="$TMP/home" bash "$TMP/$INSTALLER_REL/venv-install.sh" vastai show 2>&1)
has "$out" "vastai==" "vastai show line"
out=$(VENV_INSTALL_TEST_MODE=1 VENV_INSTALL_TEST_ROOT="$ROOT" HOME="$TMP/home" bash "$TMP/$INSTALLER_REL/venv-install.sh" gsc show install 2>&1); rc=$?
is "$rc" 64 "show with install is a usage error"

# 1. plan: names the dependency moves, changes nothing
reset
before=$(vers "$GSC")
out=$(DRY=1 run "$SCRIPT" gsc); rc=$?
is "$rc" 0 "plan exit code: $out"
has "$out" "WARN gsc behind" "plan names the venv"
has "$out" "pyasn1 0.5.0->0.6.1" "plan names a dependency move"
has "$out" "DRY_RUN=0" "plan names the promote command"
is "$(vers "$GSC")" "$before" "a plan changed the venv"
has "$(cat "$TMP/state/uv.log")" "dry=1" "plan went through the resolver's dry run"
hasnt "$(cat "$TMP/state/uv.log")" "dry=0" "plan applied something"

# 2. upgrade: pins held, the rest moves, under the floor, smoke ran
reset
printf 2.99.0 >"$TMP/state/target/google-auth"            # the registry has a newer release of a pin
printf 2.300.0 >"$TMP/state/target/google-api-python-client"
out=$(run "$SCRIPT"); rc=$?
is "$rc" 0 "upgrade exit code: $out"
has "$out" "UPGRADED gsc" "gsc upgrade reported"
has "$out" "UPGRADED vastai" "vastai upgrade reported"
v=$(vers "$GSC")
has "$v" "google-auth==2.62.0" "pin google-auth moved: $v"
has "$v" "google-api-python-client==2.201.0" "pin google-api-python-client moved: $v"
has "$v" "pyasn1==0.6.1" "dependency pyasn1 not upgraded: $v"
has "$v" "cachetools==5.5.0" "dependency cachetools not upgraded: $v"
has "$(vers "$VAST")" "vastai==1.8.3" "vastai pin moved"
has "$(vers "$VAST")" "pyasn1==0.6.1" "vastai dependency not upgraded"
log=$(cat "$TMP/state/uv.log")
has "$log" "google-api-python-client==2.201.0 google-auth==2.62.0 dry=0 exclude=20" "the apply did not carry the pins and a floor"
case $log in *"dry=0 exclude=2020-01-01"*) bad "the apply ran under the stray exclude-newer, not the planned floor" ;; *) ok ;; esac
is "$(cat "$TMP/state/syncs.log")" "" "a good upgrade rolled back"
out=$(run "$SCRIPT" gsc); has "$out" "current" "a second run finds nothing left"
VENV_INSTALL_TEST_MODE=1 VENV_INSTALL_TEST_ROOT="$ROOT" HOME="$TMP/home" bash "$TMP/$INSTALLER_REL/venv-install.sh" gsc check >/dev/null 2>&1 && ok || bad "the upgraded gsc venv no longer holds its pins"

# 3. the release-age floor: a version newer than the floor is not taken
# The fake registry shows state/old/<pkg> only when the floor is over 7 days back.
reset
printf 0.7.0 >"$TMP/state/target/pyasn1"; printf 0.6.1 >"$TMP/state/old/pyasn1"
out=$(run "$SCRIPT" gsc); rc=$?
is "$rc" 0 "default floor exit code: $out"
has "$(vers "$GSC")" "pyasn1==0.7.0" "the default 3-day floor did not take the newest release: $out"
reset
printf 0.7.0 >"$TMP/state/target/pyasn1"; printf 0.6.1 >"$TMP/state/old/pyasn1"
out=$(PIPX_UPDATE_MIN_AGE_DAYS=30 run "$SCRIPT" gsc); rc=$?
is "$rc" 0 "30-day floor exit code: $out"
has "$(vers "$GSC")" "pyasn1==0.6.1" "PIPX_UPDATE_MIN_AGE_DAYS did not reach the resolver: $out"

# 4. planted smoke failure: the venv is rolled back and the run fails
reset
before=$(vers "$GSC")
touch "$TMP/state/break-google-api-python-client"          # the upgrade removes a module the tool imports
out=$(run "$SCRIPT" gsc); rc=$?
is "$rc" 1 "a broken upgrade must exit 1: $out"
has "$out" "smoke check failed: gsc" "the failure is the smoke check's"
has "$out" "rolled back to" "no rollback reported"
is "$(vers "$GSC")" "$before" "the freeze was not restored"
VENV_INSTALL_TEST_MODE=1 VENV_INSTALL_TEST_ROOT="$ROOT" HOME="$TMP/home" bash "$TMP/$INSTALLER_REL/venv-install.sh" gsc check >/dev/null 2>&1 && ok || bad "the rolled-back venv does not hold its pins and import"
has "$(cat "$TMP/state/notify.log")" "rolled back" "the failure was not notified"
# a rollback that cannot run is not reported as one
reset; touch "$TMP/state/break-google-api-python-client" "$TMP/state/fail-sync"
out=$(run "$SCRIPT" gsc); rc=$?
is "$rc" 1 "failed rollback exit code"
has "$out" "ROLLBACK FAILED" "a failed rollback was reported as a success"
# a vastai upgrade that removes bin/vastai is the same failure, for the other venv
reset; touch "$TMP/state/break-vastai"
out=$(run "$SCRIPT" vastai); rc=$?
is "$rc" 1 "vastai break exit code: $out"
[ -x "$VAST/bin/vastai" ] && ok || bad "bin/vastai was not put back by the rollback"
# a vastai upgrade that makes the vendor module fail to import (what a broken requests does) is caught too
reset; touch "$TMP/state/break-vastai-dep"
out=$(run "$SCRIPT" vastai); rc=$?
is "$rc" 1 "a vastai dependency that breaks the import must exit 1: $out"
has "$out" "smoke check failed: vastai" "the broken vastai import was not caught by the smoke check"
has "$out" "rolled back to" "no rollback reported for the broken vastai import"
VENV_INSTALL_TEST_MODE=1 VENV_INSTALL_TEST_ROOT="$ROOT" HOME="$TMP/home" bash "$TMP/$INSTALLER_REL/venv-install.sh" vastai check >/dev/null 2>&1 && ok || bad "the rolled-back vastai venv does not pass its check"
# a venv that already fails its smoke check is not blamed on the upgrade
reset; rm -rf "$(ls -d "$GSC"/lib/python*/site-packages)/googleapiclient"
out=$(run "$SCRIPT" gsc); rc=$?
is "$rc" 0 "an already-broken venv is not held to the check: $out"
has "$out" "already fails its smoke check" "no warning for a venv that was broken before"

# 5. skips and edges
reset; rm -rf "$VAST"
out=$(run "$SCRIPT"); rc=$?
is "$rc" 0 "a missing vastai venv exit code: $out"
hasnt "$out" "vastai" "a missing venv was not skipped quietly"
has "$out" "UPGRADED gsc" "gsc did not run beside a missing vastai venv"
PATH="$TMP/bin:/usr/bin:/bin" HOME="$TMP/home" VENV_INSTALL_TEST_MODE=1 VENV_INSTALL_TEST_ROOT="$ROOT" bash "$SCRIPT" --any-installed && ok || bad "--any-installed false with a venv"
rm -rf "$GSC"
PATH="$TMP/bin:/usr/bin:/bin" HOME="$TMP/home" VENV_INSTALL_TEST_MODE=1 VENV_INSTALL_TEST_ROOT="$ROOT" bash "$SCRIPT" --any-installed && bad "--any-installed true with no venv" || ok
out=$(run "$SCRIPT"); rc=$?
is "$rc" 0 "no venvs exit code: $out"
has "$out" "no gsc or vastai venv" "no venvs message"
reset
mkdir -p "$TMP/nouv"
out=$(PATH="$TMP/nouv:/usr/bin:/bin" HOME="$TMP/home" VENV_INSTALL_TEST_MODE=1 VENV_INSTALL_TEST_ROOT="$ROOT" bash "$SCRIPT" 2>&1); rc=$?
is "$rc" 1 "missing uv exit code: $out"
has "$out" "uv not found" "missing uv message"
# a held lock is a typed skip, and the venv is untouched
reset
exec 8>"$ROOT/.local/share/gsc-cli/.venv.install.lock"; flock 8
before=$(vers "$GSC")
out=$(VENV_UPDATE_LOCK_WAIT=1 run "$SCRIPT" gsc); rc=$?
exec 8>&-
is "$rc" 0 "a held lock exit code: $out"
has "$out" "skipped (an install or upgrade has held" "a held lock was not reported"
is "$(vers "$GSC")" "$before" "an upgrade ran without the lock"
# a resolver that fails leaves the venv alone and says so
reset; touch "$TMP/state/fail-resolve"
before=$(vers "$GSC")
out=$(run "$SCRIPT" gsc); rc=$?
has "$out" "target unknown" "a resolver failure was not reported"
is "$(vers "$GSC")" "$before" "a resolver failure changed the venv"
# the overlay's tool-smoke line replaces the built-in smoke command
reset
printf 'gsc %s/bin/python -I -c "import sys; sys.exit(3)"\n' "$GSC" >"$TMP/smoke"
out=$(SMOKEFILE=$TMP/smoke run "$SCRIPT" gsc); rc=$?
has "$out" "already fails its smoke check" "the overlay smoke line did not replace the built-in"

# 6. tool-update.sh runs the pass, carries its exit code, gates on it
tu() {
  PATH="$TMP/bin:/usr/bin:/bin" HOME="$TMP/home" VENV_INSTALL_TEST_MODE=1 VENV_INSTALL_TEST_ROOT="$ROOT" \
  TOOL_UPDATE_BIN_DIR="$TMP/emptybin" TOOL_UPDATE_BACKUP_DIR="$TMP/bk" UV_EXCLUDE_NEWER=2020-01-01T00:00:00Z \
  DRY_RUN="${DRY:-0}" bash "$TOOLS" "$@" 2>&1
}
reset
out=$(DRY=1 tu venvs); rc=$?
is "$rc" 0 "tool-update.sh venvs plan exit code: $out"
has "$out" "WARN gsc behind" "tool-update.sh venvs did not plan"
out=$(tu venvs); rc=$?
is "$rc" 0 "tool-update.sh venvs exit code: $out"
has "$out" "UPGRADED gsc" "tool-update.sh did not run the venv pass"
hasnt "$out" "none of the" "all-missing guard fired on a host with only these venvs"
reset; touch "$TMP/state/break-google-api-python-client"
out=$(tu venvs); rc=$?
is "$rc" 1 "a venv rollback was not carried by tool-update.sh: $out"
PATH="$TMP/bin:/usr/bin:/bin" HOME="$TMP/home" VENV_INSTALL_TEST_MODE=1 VENV_INSTALL_TEST_ROOT="$ROOT" TOOL_UPDATE_BIN_DIR="$TMP/emptybin" bash "$TOOLS" --any-installed && ok || bad "tool-update.sh gate ignores these venvs"
out=$(DRY=1 tu xf); hasnt "$out" "WARN gsc" "a pass named for another tool ran the venv pass"
reset
out=$(TOOL_UPDATE_TABLE='nonexist|o/r|a|c|raw|m|nonexist' DRY=1 tu); hasnt "$out" "gsc" "the test table override reached the venvs"

echo "venv-update: $pass passed, $fail failed"
[ "$fail" -eq 0 ]
