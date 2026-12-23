#!/usr/bin/env bash
# Tests for scripts/pipx-update.sh, scripts/uv-tool-update.sh, their shared
# scripts/lib/py-env-upgrade.sh and their hook in tool-update.sh.
#
# pipx, uv and each venv's python are fakes on PATH; the real host's tools are never
# touched. The fakes keep one `uv pip freeze`-style file per venv, so a plan, an apply, a
# check and a roll-back act on state the assertions can read back. What the fakes stand
# in for: the resolver (a package moves to the file state/target/<pkg>, or to
# state/old/<pkg> when the floor is more than 7 days back), the upgrade commands, and
# `uv pip check`/`sync`. `pipx upgrade` moves only the tool's own package: pipx 1.21 on
# the uv backend passes `--upgrade-package <tool>`, so uv keeps every installed dependency
# it can (measured with pipx 1.21.3 and uv 0.13.7 in a scratch home; pipx 1.18 moved every
# package). `uv pip install --upgrade` without --dry-run and `uv tool upgrade` move every
# package in the venv.
# The suite runs with a stray UV_EXCLUDE_NEWER in the environment, so a step that must
# run without the floor (the roll-back) or under the planned one (the apply) shows it.
# The opt-in smoke check (the overlay file tool-smoke) runs a fake console script in each
# venv's bin directory, which reads the venv's freeze file to decide whether the tool "still
# starts".
# The scripts are copied to a scratch directory so a fake notify.sh sees what they report.
set -uo pipefail

REPO=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
TMP=$(mktemp -d) || exit 1
trap 'rm -rf "$TMP"' EXIT
export FAKE_TMP=$TMP

mkdir -p "$TMP/scripts/lib"
cp "$REPO/scripts/pipx-update.sh" "$REPO/scripts/uv-tool-update.sh" "$REPO/scripts/tool-update.sh" "$TMP/scripts/"
cp "$REPO/scripts/lib/py-env-upgrade.sh" "$TMP/scripts/lib/"
printf '#!/usr/bin/env bash\necho "$2|$1" >>"$FAKE_TMP/state/notify.log"\n' >"$TMP/scripts/notify.sh"
chmod +x "$TMP/scripts/notify.sh"
SCRIPT=$TMP/scripts/pipx-update.sh
UVSCRIPT=$TMP/scripts/uv-tool-update.sh
TOOLS=$TMP/scripts/tool-update.sh

pass=0 fail=0
ok()  { pass=$((pass + 1)); }
bad() { fail=$((fail + 1)); echo "FAIL: $*" >&2; }
has() { case $1 in *"$2"*) ok ;; *) bad "$3 (wanted '$2' in: $1)" ;; esac; }
hasnt() { case $1 in *"$2"*) bad "$3 (found '$2' in: $1)" ;; *) ok ;; esac; }
is() { [ "$1" = "$2" ] && ok || bad "$3 (wanted '$2', got '$1')"; }

mkdir -p "$TMP/bin" "$TMP/venvs" "$TMP/uvtools" "$TMP/state" "$TMP/home" "$TMP/emptybin"

# Fakes.
# visible PKG: the target file the floor in UV_EXCLUDE_NEWER can see.
cat >"$TMP/bin/visible" <<'EOF'
#!/usr/bin/env bash
f="$FAKE_TMP/state/target/$1"
if [ -e "$FAKE_TMP/state/old/$1" ] && [ $(( $(date -u +%s) - $(date -u -d "$UV_EXCLUDE_NEWER" +%s) )) -gt 604800 ]; then
  f="$FAKE_TMP/state/old/$1"
fi
printf '%s' "$f"
EOF
# applyvenv NAME [main]: what the upgrade commands do. Every package in the venv moves to
# what the floor can see; with `main` only the tool's own package does (`pipx upgrade`).
# Failure switches live in state/{fail,noland,partial,breakcheck,hang}/NAME; the manager's
# own record gets a line appended so a roll-back shows.
cat >"$TMP/bin/applyvenv" <<'EOF'
#!/usr/bin/env bash
S=$FAKE_TMP/state; v=$1; mode=${2:-all}
echo "$v exclude=${UV_EXCLUDE_NEWER:-} backend=${PIPX_DEFAULT_BACKEND:-}" >>"$S/upgrades.log"
if [ -e "$S/fail/$v" ]; then
  sed -i '1!{s/==.*/==0.0.1/}' "$S/venv/$v/freeze"   # dies half way through, dependencies already moved
  echo "boom resolving $v" >&2; exit 1
fi
[ -e "$S/noland/$v" ] && exit 0
first=1; : >"$S/venv/$v/new"
while IFS== read -r p _ c; do
  t=$(cat "$(bash "$FAKE_TMP/bin/visible" "$p")" 2>/dev/null)
  if [ -n "$t" ] && { [ "$first" = 1 ] || { [ "$mode" = all ] && [ ! -e "$S/partial/$v" ]; }; }; then c=$t; fi
  first=0; echo "$p==$c" >>"$S/venv/$v/new"
done <"$S/venv/$v/freeze"
mv "$S/venv/$v/new" "$S/venv/$v/freeze"
for m in "$FAKE_TMP/venvs/$v/pipx_metadata.json" "$FAKE_TMP/uvtools/$v/uv-receipt.toml"; do
  [ -f "$m" ] && echo "# upgraded" >>"$m"
done
r=$FAKE_TMP/uvtools/$v/uv-receipt.toml
if [ -f "$r" ]; then   # `uv tool upgrade` records the floor it ran under
  sed -i -e '/^exclude-newer = /d' -e '/^\[tool.options\]/d' "$r"
  printf '[tool.options]\nexclude-newer = "%s"\n' "${UV_EXCLUDE_NEWER:-}" >>"$r"
fi
[ -e "$S/hang/$v" ] && [ "$mode" = all ] && sleep 4
[ -e "$S/breakcheck/$v" ] && touch "$S/checkfail/$v"
exit 0
EOF
cat >"$TMP/bin/pipx" <<'EOF'
#!/usr/bin/env bash
case "$1" in
  list) cat "$FAKE_TMP/state/list.json" ;;
  environment) echo "$FAKE_TMP/venvs" ;;
  upgrade)   # the venv is the last argument; flags before it are logged; state/pipxfail/NAME fails this step only
    shift; flags=""
    while [ $# -gt 1 ]; do flags="$flags $1"; shift; done
    echo "upgrade$flags $1" >>"$FAKE_TMP/state/pipx.log"
    [ -e "$FAKE_TMP/state/pipxfail/$1" ] && { echo "pipx could not upgrade $1" >&2; exit 1; }
    exec bash "$FAKE_TMP/bin/applyvenv" "$1" main ;;
  *) exit 2 ;;
esac
EOF
cat >"$TMP/bin/uv" <<'EOF'
#!/usr/bin/env bash
S=$FAKE_TMP/state
venv_of() { basename "$(dirname "$(dirname "$1")")"; }
case "$1 $2" in
  "pip install")
    shift 2; py=""; reqs=(); dry=0
    while [ $# -gt 0 ]; do case $1 in --python) py=$2; shift 2 ;; --dry-run) dry=1; shift ;; --*) shift ;; *) reqs+=("$1"); shift ;; esac; done
    v=$(venv_of "$py")
    echo "${reqs[*]} exclude=${UV_EXCLUDE_NEWER:-}" >>"$S/uv.log"
    main=${reqs[0]%%[*}
    [ -e "$S/fail/uv-$main" ] && { echo "error: network unreachable" >&2; exit 2; }
    [ "$dry" = 0 ] && exec bash "$FAKE_TMP/bin/applyvenv" "$v"
    echo "Resolved ${#reqs[@]} packages in 1ms"
    out=""
    while IFS== read -r p _ c; do
      t=$(cat "$(bash "$FAKE_TMP/bin/visible" "$p")" 2>/dev/null)
      [ -n "$t" ] && [ "$t" != "$c" ] && out="$out $(printf ' - %s==%s\n + %s==%s\n' "$p" "$c" "$p" "$t")"$'\n'
      [ -e "$S/reinstall/$p" ] && out="$out $(printf ' - %s==%s\n + %s==%s\n' "$p" "$c" "$p" "$c")"$'\n'
    done <"$S/venv/$v/freeze"
    if [ -n "$out" ]; then echo "Would install packages"; printf '%s' "$out" | sed 's/^  */ /'; else echo "Would make no changes"; fi ;;
  "pip freeze") cat "$S/venv/$(venv_of "$4")/freeze" ;;
  "pip check")
    v=$(venv_of "$4")
    [ -e "$S/checkfail/$v" ] && { echo "$v 1.0 requires missing-dep, which is not installed." ; exit 1; }
    echo "All installed packages are compatible" ;;
  "pip sync")
    v=$(venv_of "$4")
    echo "sync $v exclude=${UV_EXCLUDE_NEWER:-none}" >>"$S/syncs.log"
    cp "${@: -1}" "$S/venv/$v/freeze" ;;
  "tool dir") echo "$FAKE_TMP/uvtools" ;;
  "tool upgrade") exec bash "$FAKE_TMP/bin/applyvenv" "$3" ;;
  *) exit 2 ;;
esac
EOF
printf '#!/usr/bin/env bash\nexit 1\n' >"$TMP/bin/gh"
chmod +x "$TMP/bin/pipx" "$TMP/bin/uv" "$TMP/bin/gh"

# add_env ROOT NAME PKG VER [TARGET]: a venv under ROOT with a fake interpreter and one
# console script. The freeze file is the venv's whole state; the main package is line 1.
add_env() {
  local root=$1 name=$2 pkg=$3 ver=$4 target=${5:-}
  mkdir -p "$root/$name/bin" "$TMP/state/venv/$name" "$TMP/state/target"
  cat >"$root/$name/bin/python" <<EOF
#!/usr/bin/env bash
S=\$FAKE_TMP/state
case "\$3" in *console_scripts*) echo "$pkg"; exit 0 ;; esac
awk -F== -v p="\${@: -1}" 'function n(s) { s = tolower(s); gsub(/[-_.]+/, "-", s); return s } n(\$1) == n(p) { print \$2; f = 1 } END { exit !f }' "\$S/venv/$name/freeze"
EOF
  printf '#!/usr/bin/env bash\nexit 0\n' >"$root/$name/bin/$pkg"
  chmod +x "$root/$name/bin/python" "$root/$name/bin/$pkg"
  printf '%s==%s\n' "$pkg" "$ver" >"$TMP/state/venv/$name/freeze"
  rm -f "$TMP/state/target/$pkg" "$TMP/state/old/$pkg"
  [ -n "$target" ] && printf '%s' "$target" >"$TMP/state/target/$pkg"
  return 0
}
# add_dep NAME DEP VER [TARGET]: a dependency in NAME's venv.
add_dep() {
  printf '%s==%s\n' "$2" "$3" >>"$TMP/state/venv/$1/freeze"
  rm -f "$TMP/state/target/$2" "$TMP/state/old/$2"
  [ -n "${4:-}" ] && printf '%s' "$4" >"$TMP/state/target/$2"
  return 0
}
# ver NAME PKG: the version the venv holds.
ver() { awk -F== -v p="$2" '$1 == p { print $2 }' "$TMP/state/venv/$1/freeze"; }

VENV_JSON=""
# add_venv NAME SPEC VERSION [TARGET]: a pipx venv.
add_venv() {
  local name=$1 spec=$2 ver=$3 target=${4:-} pkg=${2%%[*}
  case $pkg in */*|*@*|*=*) pkg=$name ;; esac
  add_env "$TMP/venvs" "$name" "$pkg" "$ver" "$target"
  printf '{"orig":1}\n' >"$TMP/venvs/$name/pipx_metadata.json"
  # MAIN_EXTRA and META_EXTRA, set on the call, add JSON members to main_package and to metadata.
  VENV_JSON="${VENV_JSON}${VENV_JSON:+,}\"$name\":{\"metadata\":{\"main_package\":{\"package_or_url\":\"$spec\",\"package_version\":\"$ver\"${MAIN_EXTRA:-}}${META_EXTRA:-}}}"
  printf '{"venvs":{%s}}' "$VENV_JSON" >"$TMP/state/list.json"
}
# add_uv NAME REQS VERSION [TARGET]: a uv tool; REQS is the receipt's requirements array body.
add_uv() {
  local name=$1 reqs=$2 ver=$3 target=${4:-}
  add_env "$TMP/uvtools" "$name" "$name" "$ver" "$target"
  printf '[tool]\nrequirements = [%s]\nentrypoints = []\n' "$reqs" >"$TMP/uvtools/$name/uv-receipt.toml"
}

SKIP="$TMP/skiplist"
printf '# held back: a live job runs this venv\nBittensor_CLI  # trailing\n' >"$SKIP"
UVSKIP="$TMP/uvskiplist"
printf '# held back\nskipped_uv\n' >"$UVSKIP"

reset() {
  VENV_JSON=""
  rm -rf "$TMP/state" "$TMP/venvs" "$TMP/uvtools"
  mkdir -p "$TMP/state/venv" "$TMP/venvs" "$TMP/uvtools"
  for d in fail noland partial breakcheck checkfail old target hang reinstall pipxfail; do mkdir -p "$TMP/state/$d"; done
  : >"$TMP/state/upgrades.log"; : >"$TMP/state/uv.log"; : >"$TMP/state/syncs.log"; : >"$TMP/state/notify.log"
  : >"$TMP/state/pipx.log"
  printf '{"venvs":{}}' >"$TMP/state/list.json"
}
base_set() {
  reset
  add_venv ruff ruff 0.17.3 0.17.7
  add_venv claude-swap claude-swap 0.29.0 1.6.0
  add_venv bittensor-cli bittensor-cli 9.23.2 9.30.0
  add_venv hmz "git+https://example.test/x/y@abc123" 0.0.0 9.9.9
  add_venv localtool "/tmp/gone/localtool" 0.1.0 0.2.0
  add_venv pinned "pinned==1.0" 1.0 2.0
  add_venv fresh fresh 3.0.0 2.9.0
  add_venv same same 1.0.0 1.0.0
  add_venv Odd_Name Odd_Name 1.0.0 1.1.0
}

run() {
  PATH="$TMP/bin:/usr/bin:/bin" HOME="$TMP/home" PIPX_UPDATE_SKIP_FILE="$SKIP" UV_EXCLUDE_NEWER=2020-01-01T00:00:00Z \
  TOOL_SMOKE_FILE="${SMOKEFILE:-$TMP/no-such-smoke-file}" TOOL_SMOKE_TIMEOUT="${SMOKE_TIMEOUT:-}" \
  DRY_RUN="${DRY:-0}" bash "$SCRIPT" "$@" 2>&1
}
runuv() {
  PATH="$TMP/bin:/usr/bin:/bin" HOME="$TMP/home" UV_TOOL_UPDATE_SKIP_FILE="$UVSKIP" UV_EXCLUDE_NEWER=2020-01-01T00:00:00Z \
  TOOL_SMOKE_FILE="${SMOKEFILE:-$TMP/no-such-smoke-file}" TOOL_SMOKE_TIMEOUT="${SMOKE_TIMEOUT:-}" \
  DRY_RUN="${DRY:-0}" bash "$UVSCRIPT" "$@" 2>&1
}
floor_age() {  # floor_age LOGFILE PATTERN: seconds old the floor on the first matching line is
  local ts; ts=$(sed -n "s/^$2 exclude=\\([^ ]*\\).*/\\1/p" "$1" | head -1)
  [ -n "$ts" ] && echo $(( $(date -u +%s) - $(date -u -d "$ts" +%s) )) || echo -1
}

# 1. plan form: reports current -> target, flags a major jump, changes nothing
base_set
out=$(DRY=1 run)
has "$out" "WARN ruff behind: 0.17.3 -> 0.17.7" "plan lacks ruff line"
has "$out" "claude-swap behind: 0.29.0 -> 1.6.0 MAJOR" "plan did not flag the major jump"
hasnt "$out" "ruff behind: 0.17.3 -> 0.17.7 MAJOR" "minor jump flagged as major"
[ ! -s "$TMP/state/upgrades.log" ] && ok || bad "plan form ran pipx upgrade"
is "$(ver ruff ruff)" 0.17.3 "plan form changed a version"

# 2. the floor reaches the resolver: RFC 3339, about 3 days back
ts=$(sed -n 's/^ruff exclude=//p' "$TMP/state/uv.log" | head -1)
case $ts in [0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]Z) ok ;; *) bad "floor is not RFC 3339: '$ts'" ;; esac
age=$(floor_age "$TMP/state/uv.log" ruff)
[ "$age" -ge 259190 ] && [ "$age" -le 259500 ] && ok || bad "floor is $age s old, wanted ~259200"

# 3. skips: overlay name (any spelling), git URL, local path, pinned spec
has "$out" "bittensor-cli: 9.23.2 — skipped (listed in" "overlay name not skipped"
has "$out" "hmz: 0.0.0 — skipped (spec is not a plain PyPI requirement" "git spec not skipped"
has "$out" "localtool: 0.1.0 — skipped (spec is not a plain PyPI requirement" "path spec not skipped"
has "$out" "pinned: 1.0 — skipped (spec is not a plain PyPI requirement" "pinned spec not skipped"
asked=$(cat "$TMP/state/uv.log")
hasnt "$asked" "bittensor-cli" "resolver was asked about a skipped tool"
hasnt "$asked" "pinned" "resolver was asked about a non-plain spec"

# 4. never lowered; current is a no-op; name spelling is normalised
has "$out" "fresh: 3.0.0 (newest outside the floor 2.9.0) — ahead of floor" "downgrade not refused"
has "$out" "same: 1.0.0 — current" "current not recognised"
has "$out" "Odd_Name behind: 1.0.0 -> 1.1.0" "underscore name not resolved"

# 5. apply: upgrades eligible tools, on the uv backend with the floor, exit 0
out=$(run); rc=$?
is "$rc" 0 "clean apply exit code: $out"
has "$out" "UPGRADED ruff 0.17.3 -> 0.17.7" "ruff not upgraded"
has "$out" "UPGRADED claude-swap 0.29.0 -> 1.6.0 MAJOR" "major upgrade not marked"
log=$(cat "$TMP/state/upgrades.log")
has "$log" "ruff exclude=2" "upgrade ran without the floor"
has "$log" "backend=uv" "upgrade not on the uv backend"
hasnt "$log" "bittensor-cli" "skipped tool was upgraded"
hasnt "$log" "hmz" "git-installed tool was upgraded"
hasnt "$log" "fresh" "tool ahead of the floor was upgraded"
is "$(ver bittensor-cli bittensor-cli)" 9.23.2 "skipped tool changed version"
is "$(ver same same)" 1.0.0 "current tool changed"
hasnt "$log" "same exclude" "an empty plan still ran an upgrade"

# 6. one failure does not stop the rest; exit 1; the half-done upgrade is rolled back
base_set; touch "$TMP/state/fail/claude-swap"
add_dep claude-swap somedep 1.0.0 1.1.0
out=$(run); rc=$?
is "$rc" 1 "a failed upgrade exit code"
has "$out" "FAIL: pipx upgrade claude-swap: boom resolving claude-swap" "failure not reported"
has "$out" "rolled back to 0.29.0" "failure not rolled back"
is "$(ver claude-swap somedep)" 1.0.0 "failed upgrade left the dependency moved"
is "$(ver claude-swap claude-swap)" 0.29.0 "failed upgrade left the tool moved"
has "$out" "UPGRADED ruff" "tool before the failure not upgraded"
has "$out" "UPGRADED Odd_Name" "tool after the failure skipped"
has "$(cat "$TMP/state/notify.log")" "input|pipx upgrade claude-swap FAILED" "failure not sent to the notify path"

# 7. a failing SKIPPED tool and an unresolvable target both leave exit 0
base_set; touch "$TMP/state/fail/bittensor-cli" "$TMP/state/fail/uv-ruff"
out=$(run); rc=$?
is "$rc" 0 "skipped failure or unresolved target exit code: $out"
has "$out" "ruff: 0.17.3 (target unknown: error: network unreachable); leaving in place" "resolver failure not reported"
has "$out" "UPGRADED claude-swap" "others did not proceed after a resolver failure"

# 8. an upgrade that did not land counts as failed, and is rolled back
base_set; touch "$TMP/state/noland/ruff"
out=$(run ruff); rc=$?
is "$rc" 1 "unlanded upgrade exit code: $out"
has "$out" "after upgrade ruff reports '0.17.3', expected 0.17.7" "unlanded upgrade not caught"

# 9. missing tools
mkdir -p "$TMP/nopipx" "$TMP/onlypipx"
out=$(PATH="$TMP/nopipx:/usr/bin:/bin" HOME="$TMP/home" bash "$SCRIPT" 2>&1); rc=$?
{ [ $rc -eq 0 ] && has "$out" "pipx: not installed" "no pipx message"; } || bad "missing pipx exited $rc"
cp "$TMP/bin/pipx" "$TMP/onlypipx/pipx"
out=$(PATH="$TMP/onlypipx:/usr/bin:/bin" HOME="$TMP/home" bash "$SCRIPT" 2>&1); rc=$?
{ [ $rc -eq 1 ] && has "$out" "uv not found" "no uv message"; } || bad "missing uv exited $rc: $out"
base_set
PATH="$TMP/bin:/usr/bin:/bin" bash "$SCRIPT" --any-installed && ok || bad "--any-installed false with venvs"

# 10. tool-update.sh runs the pass, carries its exit code, and skips the all-missing
#        guard on a host that has pipx tools but none of the table's
tu() {
  PATH="$TMP/bin:/usr/bin:/bin" HOME="$TMP/home" PIPX_UPDATE_SKIP_FILE="$SKIP" UV_TOOL_UPDATE_SKIP_FILE="$UVSKIP" \
  TOOL_UPDATE_BIN_DIR="$TMP/emptybin" TOOL_UPDATE_BACKUP_DIR="$TMP/bk" \
  DRY_RUN="${DRY:-0}" bash "$TOOLS" "$@" 2>&1
}
base_set
out=$(tu); rc=$?
is "$rc" 0 "pipx-only host exit code: $out"
has "$out" "UPGRADED ruff" "tool-update.sh did not run the pipx pass"
hasnt "$out" "none of the" "all-missing guard fired on a host with pipx tools"
base_set; touch "$TMP/state/fail/ruff"
out=$(tu); rc=$?
is "$rc" 1 "pipx failure not propagated by tool-update.sh"
base_set
out=$(DRY=1 tu pipx); rc=$?
{ [ $rc -eq 0 ] && has "$out" "WARN ruff behind" "tool-update.sh pipx did not plan"; } || bad "tool-update.sh pipx exited $rc"
hasnt "$out" "uv tool:" "tool-update.sh pipx also ran the uv tool pass"
PATH="$TMP/bin:/usr/bin:/bin" HOME="$TMP/home" TOOL_UPDATE_BIN_DIR="$TMP/emptybin" bash "$TOOLS" --any-installed && ok || bad "--any-installed ignores pipx venvs"
mkdir -p "$TMP/home2"
PATH="$TMP/nopipx:/usr/bin:/bin" HOME="$TMP/home2" TOOL_UPDATE_BIN_DIR="$TMP/emptybin" bash "$TOOLS" --any-installed && bad "--any-installed true with nothing installed" || ok
# the test table override never reaches pipx or uv tools
base_set; add_uv uvx '{ name = "uvx" }' 1.0.0 1.1.0
out=$(TOOL_UPDATE_TABLE='
nothing|x/y|a|b|raw|a|nothing
' tu); rc=$?
has "$out" "not installed" "table override run"
hasnt "$(cat "$TMP/state/upgrades.log")" "ruff" "table override reached pipx"
hasnt "$(cat "$TMP/state/upgrades.log")" "uvx" "table override reached uv tools"

# 11. a new major waits 14 days. heldmajor's 2.0.0 is younger, so it takes the newest
#     1.x; stuckmajor has no newer 1.x, so it stays; claude-swap's 1.6.0 is old enough
#     and goes through under the 14-day floor. Minors keep the 3-day floor.
base_set
add_venv heldmajor heldmajor 1.4.0 2.0.0; printf '1.5.0' >"$TMP/state/old/heldmajor"
add_venv stuckmajor stuckmajor 1.4.0 2.0.0; printf '1.4.0' >"$TMP/state/old/stuckmajor"
out=$(DRY=1 run)
has "$out" "heldmajor: major 2.0.0 held until 14 days old" "young major not held"
has "$out" "WARN heldmajor behind: 1.4.0 -> 1.5.0 (" "held major did not fall back to the newest 1.x"
hasnt "$out" "heldmajor behind: 1.4.0 -> 2.0.0" "young major planned"
has "$out" "stuckmajor: 1.4.0 — current" "major with no newer minor not left current"
has "$out" "claude-swap behind: 0.29.0 -> 1.6.0 MAJOR" "old-enough major not planned"
out=$(run); rc=$?
is "$rc" 0 "major-hold apply exit code: $out"
has "$out" "UPGRADED heldmajor 1.4.0 -> 1.5.0" "held major did not take the newest 1.x"
is "$(ver stuckmajor stuckmajor)" 1.4.0 "stuck major changed version"
age=$(floor_age "$TMP/state/upgrades.log" claude-swap)
[ "$age" -ge 1209590 ] && [ "$age" -le 1209900 ] && ok || bad "major upgrade ran under a $age s floor, wanted ~1209600"
age=$(floor_age "$TMP/state/upgrades.log" ruff)
[ "$age" -ge 259190 ] && [ "$age" -le 259500 ] && ok || bad "minor upgrade ran under a $age s floor, wanted ~259200"

# 12. (a) the tool is current but a dependency is stale: the dependency is planned and
#     upgraded, under the same floor, and the tool is not reported current
reset
add_venv depmain depmain 1.0.0 1.0.0; add_dep depmain filelock 4.2.10 4.5.3; add_dep depmain otherdep 2.0.0 2.0.1
out=$(DRY=1 run)
has "$out" "WARN depmain behind: 1.0.0, dependencies stale: filelock 4.2.10->4.5.3, otherdep 2.0.0->2.0.1 (promote: DRY_RUN=0" "dependency-only plan not reported"
hasnt "$out" "depmain: 1.0.0 — current" "stale dependency reported current"
[ ! -s "$TMP/state/upgrades.log" ] && ok || bad "plan form upgraded a dependency"
out=$(run); rc=$?
is "$rc" 0 "dependency upgrade exit code: $out"
has "$out" "UPGRADED depmain 1.0.0 -> 1.0.0 [dependencies: filelock 4.2.10->4.5.3" "dependency upgrade not reported"
is "$(ver depmain filelock)" 4.5.3 "dependency not upgraded"
is "$(ver depmain otherdep)" 2.0.1 "second dependency not upgraded"
age=$(floor_age "$TMP/state/upgrades.log" depmain)
[ "$age" -ge 259190 ] && [ "$age" -le 259500 ] && ok || bad "dependency upgrade ran under a $age s floor, wanted ~259200"
has "$(cat "$TMP/state/notify.log")" "complete|pipx tools auto-updated: depmain dependencies" "dependency upgrade not announced"
# the apply is the planned resolver call, then one `pipx upgrade` to refresh pipx's record
applied=$(grep '^depmain ' "$TMP/state/upgrades.log")
is "$(printf '%s\n' "$applied" | wc -l | tr -d ' ')" 2 "the apply was not one resolver call and one pipx upgrade: $applied"
hasnt "$(printf '%s\n' "$applied" | head -1)" "backend=uv" "pipx ran before the resolver call"
has "$(printf '%s\n' "$applied" | tail -1)" "backend=uv" "pipx did not run after the resolver call to refresh its record"
# a second run finds nothing to do: (b) an empty plan is current and runs nothing
: >"$TMP/state/upgrades.log"
out=$(run)
has "$out" "depmain: 1.0.0 — current" "second run not current"
[ ! -s "$TMP/state/upgrades.log" ] && ok || bad "an empty plan ran an upgrade"

# 13. (c) a dependency's new major waits the major floor; the minors beside it move now
reset
add_venv majdep majdep 1.0.0 1.0.0
add_dep majdep younglib 1.0.0 2.0.0; printf '1.5.0' >"$TMP/state/old/younglib"
add_dep majdep stucklib 1.0.0 2.0.0; printf '1.0.0' >"$TMP/state/old/stucklib"
add_dep majdep patchlib 3.1.0 3.1.2
out=$(DRY=1 run)
has "$out" "majdep: major younglib 2.0.0 held until 14 days old" "young dependency major not held"
has "$out" "majdep: major stucklib 2.0.0 held until 14 days old" "second held major not reported"
has "$out" "younglib 1.0.0->1.5.0" "held dependency major did not fall back to the newest 1.x"
hasnt "$out" "younglib 1.0.0->2.0.0" "young dependency major planned"
out=$(run); rc=$?
is "$rc" 0 "held dependency major apply exit code: $out"
is "$(ver majdep younglib)" 1.5.0 "held dependency major moved past the hold"
is "$(ver majdep stucklib)" 1.0.0 "stuck dependency moved"
is "$(ver majdep patchlib)" 3.1.2 "patch beside a held major not applied"
age=$(floor_age "$TMP/state/upgrades.log" majdep)
[ "$age" -ge 1209590 ] && [ "$age" -le 1209900 ] && ok || bad "a plan with a major ran under a $age s floor, wanted ~1209600"
reset   # a dependency major that is old enough goes through, flagged MAJOR
add_venv oldmajor oldmajor 1.0.0 1.0.0; add_dep oldmajor biglib 1.0.0 2.0.0
out=$(run)
has "$out" "UPGRADED oldmajor 1.0.0 -> 1.0.0 MAJOR [dependencies: biglib 1.0.0->2.0.0" "old-enough dependency major not applied and flagged"
reset   # a major whose first release is old enough enters there; its young patch is not held 14 days
add_venv majentry majentry 1.0.0 1.0.0; add_dep majentry entrylib 1.0.0 2.0.1; printf '2.0.0' >"$TMP/state/old/entrylib"
out=$(run)
has "$out" "majentry: major entrylib 2.0.1: under the 14-day floor the plan takes 2.0.0, and 2.0.1 can follow on a later run" "major entry at an older release not reported as such"
hasnt "$out" "entrylib 2.0.1 held until" "a patch the next run takes was reported held for 14 days"
is "$(ver majentry entrylib)" 2.0.0 "major did not enter at its newest release past the major floor"
out=$(run)
has "$out" "UPGRADED majentry 1.0.0 -> 1.0.0 [dependencies: entrylib 2.0.0->2.0.1" "the next run did not take the patch under the ordinary floor"
is "$(ver majentry entrylib)" 2.0.1 "patch within the entered major not applied on the next run"
reset   # the same entry, but the 14-day re-plan would lower another dependency: nothing enters, so the message says held
add_venv majdown majdown 1.0.0 1.0.0; add_dep majdown entrylib 1.0.0 2.0.1; printf '2.0.0' >"$TMP/state/old/entrylib"
add_dep majdown newlib 3.0.0 3.0.0; printf '2.9.0' >"$TMP/state/old/newlib"
out=$(run)
has "$out" "majdown: major entrylib 2.0.1 held until 14 days old" "an entry the lowering guard cancels was not reported held"
hasnt "$out" "the plan takes 2.0.0" "an entry was announced for a tool left alone"
has "$out" "which would lower dependency newlib 3.0.0 to 2.9.0" "the lowering guard did not fire"
is "$(ver majdown entrylib)" 1.0.0 "a tool left alone moved"
reset   # the tool's own new major enters at an older release
add_venv majself majself 1.0.0 2.0.1; printf '2.0.0' >"$TMP/state/old/majself"
out=$(DRY=1 run)
has "$out" "majself: major 2.0.1: under the 14-day floor the plan takes 2.0.0, and 2.0.1 can follow on a later run" "the tool's own major entry not reported"

# 14. a dependency newer than the floor allows is never lowered, and holds the tool
reset
add_venv downdep downdep 1.0.0 1.0.0; add_dep downdep newlib 3.0.0 2.9.0; add_dep downdep stalelib 1.0.0 1.0.1
out=$(run); rc=$?
is "$rc" 0 "ahead-of-floor dependency exit code: $out"
has "$out" "downdep: 1.0.0 — dependency newlib 3.0.0 is newer than the floor allows (2.9.0), leaving alone" "dependency downgrade not refused"
is "$(ver downdep newlib)" 3.0.0 "dependency was lowered"
[ ! -s "$TMP/state/upgrades.log" ] && ok || bad "a plan with a downgrade was applied"

# 15. (d) verification failures roll the venv, and the manager's record, back and report FAIL
reset
add_venv breaker breaker 1.0.0 1.1.0; add_dep breaker libx 1.0.0 1.2.0; touch "$TMP/state/breakcheck/breaker"
cp "$TMP/venvs/breaker/pipx_metadata.json" "$TMP/orig-meta"; cp "$TMP/state/venv/breaker/freeze" "$TMP/orig-freeze"
add_venv partialtool partialtool 1.0.0 1.1.0; add_dep partialtool liby 1.0.0 1.2.0; touch "$TMP/state/partial/partialtool"
add_venv healthy healthy 1.0.0 1.1.0
add_venv sickbefore sickbefore 1.0.0 1.1.0; touch "$TMP/state/checkfail/sickbefore"
out=$(run); rc=$?
is "$rc" 1 "verification failure exit code: $out"
has "$out" "FAIL: verification of breaker failed: uv pip check failed" "pip check failure not reported"
has "$out" "rolled back to 1.0.0" "pip check failure not rolled back"
cmp -s "$TMP/state/venv/breaker/freeze" "$TMP/orig-freeze" && ok || bad "freeze after roll-back differs from the snapshot: $(cat "$TMP/state/venv/breaker/freeze")"
cmp -s "$TMP/venvs/breaker/pipx_metadata.json" "$TMP/orig-meta" && ok || bad "pipx record not restored"
has "$(cat "$TMP/state/syncs.log")" "sync breaker exclude=none" "roll-back ran under the release floor"
has "$(cat "$TMP/state/notify.log")" "input|pipx upgrade breaker FAILED and was rolled back" "roll-back not sent to the notify path"
has "$out" "FAIL: verification of partialtool failed: re-plan under the same floor is not empty" "a dependency left behind not caught"
is "$(ver partialtool liby)" 1.0.0 "partial upgrade not rolled back"
is "$(ver partialtool partialtool)" 1.0.0 "partial upgrade left the tool moved"
has "$out" "UPGRADED healthy 1.0.0 -> 1.1.0" "a failure stopped the next tool"
has "$out" "sickbefore already fails uv pip check" "a venv that was already broken not named"
has "$out" "UPGRADED sickbefore" "a venv that was already broken was held to a check it never passed"

# 16. a console script that vanished in the upgrade fails verification
reset
add_venv gone gone 1.0.0 1.1.0
# this tool's upgrade deletes its own console script, as a broken release might
sed 's|    exec bash "$FAKE_TMP/bin/applyvenv" "$1" main ;;|    rm -f "$FAKE_TMP/venvs/gone/bin/gone"; exec bash "$FAKE_TMP/bin/applyvenv" "$1" main ;;|' "$TMP/bin/pipx" >"$TMP/bin/pipx2"
grep -q -F 'venvs/gone/bin/gone' "$TMP/bin/pipx2" && ok || bad "the fake pipx was not rewritten for the vanished-script case"
mv "$TMP/bin/pipx2" "$TMP/bin/pipx"; chmod +x "$TMP/bin/pipx"
out=$(run gone); rc=$?
is "$rc" 1 "missing console script exit code: $out"
has "$out" "console script gone is missing from the venv" "missing console script not caught"
has "$out" "rolled back to 1.0.0" "missing console script not rolled back"

# The uv tool pass.
# 17. (e) a tool current with a stale dependency is upgraded through `uv tool upgrade`
reset
add_uv uvplain '{ name = "uvplain" }' 1.0.0 1.0.0; add_dep uvplain libdep 2.0.0 2.1.0
add_uv uvcurrent '{ name = "uvcurrent" }' 1.0.0 1.0.0
add_uv gittool '{ name = "gittool", git = "https://user:token@example.test/x/gittool?rev=v1" }' 1.0.0 2.0.0
add_uv ranged '{ name = "ranged", specifier = ">=1,<2" }' 1.0.0 1.5.0
add_uv localpkg '{ name = "localpkg", path = "/somewhere/localpkg" }' 0.1.0 0.2.0
add_uv editpkg '{ name = "editpkg", editable = "/somewhere/editpkg" }' 0.1.0 0.2.0
add_uv skipped_uv '{ name = "skipped_uv" }' 1.0.0 2.0.0
add_uv brokenrcpt '{ name = "brokenrcpt" }' 1.0.0 2.0.0; printf 'not [ toml' >"$TMP/uvtools/brokenrcpt/uv-receipt.toml"
add_uv withtool '{ name = "withtool" }, { name = "plug" }' 1.0.0 1.1.0
out=$(DRY=1 runuv)
has "$out" "uv tool: release floor" "no floor line"
has "$out" "WARN uvplain behind: 1.0.0, dependencies stale: libdep 2.0.0->2.1.0 (promote: DRY_RUN=0" "uv tool dependency plan missing"
has "$out" "uvcurrent: 1.0.0 — current" "current uv tool not recognised"
has "$out" "gittool: 1.0.0 — skipped (requirement is not a plain PyPI name: git)" "git-sourced tool not skipped"
hasnt "$out" "example.test" "a source URL leaked into the output"
hasnt "$out" "token" "a credential leaked into the output"
has "$out" "ranged: 1.0.0 — skipped (requirement is not a plain PyPI name: pinned or ranged)" "ranged tool not skipped"
has "$out" "localpkg: 0.1.0 — skipped (requirement is not a plain PyPI name: path)" "path-sourced tool not skipped"
has "$out" "editpkg: 0.1.0 — skipped (requirement is not a plain PyPI name: editable)" "editable tool not skipped"
has "$out" "skipped_uv: 1.0.0 — skipped (listed in" "overlay name not skipped for uv tools"
has "$out" "brokenrcpt: 1.0.0 — skipped (uv-receipt.toml is unreadable)" "unreadable receipt not skipped"
has "$out" "WARN withtool behind: 1.0.0 -> 1.1.0" "tool with a --with requirement not planned"
asked=$(cat "$TMP/state/uv.log")
hasnt "$asked" "gittool" "resolver asked about a git-sourced tool"
hasnt "$asked" "ranged" "resolver asked about a ranged tool"
hasnt "$asked" "skipped_uv" "resolver asked about a skipped uv tool"
has "$asked" "withtool plug exclude=" "the --with requirement was left out of the plan"
[ ! -s "$TMP/state/upgrades.log" ] && ok || bad "uv plan form ran uv tool upgrade"
out=$(runuv); rc=$?
is "$rc" 0 "uv tool apply exit code: $out"
has "$out" "UPGRADED uvplain 1.0.0 -> 1.0.0 [dependencies: libdep 2.0.0->2.1.0" "uv tool dependency not upgraded"
is "$(ver uvplain libdep)" 2.1.0 "uv tool dependency not moved"
is "$(ver gittool gittool)" 1.0.0 "git-sourced uv tool changed"
age=$(floor_age "$TMP/state/upgrades.log" uvplain)
[ "$age" -ge 259190 ] && [ "$age" -le 259500 ] && ok || bad "uv tool upgrade ran under a $age s floor, wanted ~259200"
hasnt "$(cat "$TMP/state/upgrades.log")" "gittool" "uv tool upgrade ran for a git-sourced tool"
has "$(cat "$TMP/state/notify.log")" "complete|uv tools auto-updated:" "uv tool upgrade not announced"
: >"$TMP/state/upgrades.log"
out=$(runuv)
has "$out" "uvplain: 1.0.0 — current" "second uv run not current"
hasnt "$(cat "$TMP/state/upgrades.log")" "uvplain" "an empty uv plan ran an upgrade"

# 18. uv tool major hold, failed verification with roll-back, and failure isolation
reset
add_uv uvmaj '{ name = "uvmaj" }' 1.0.0 1.0.0; add_dep uvmaj biglib 1.0.0 2.0.0; printf '1.5.0' >"$TMP/state/old/biglib"
add_uv uvbreak '{ name = "uvbreak" }' 1.0.0 1.1.0; touch "$TMP/state/breakcheck/uvbreak"
add_uv uvfail '{ name = "uvfail" }' 1.0.0 1.1.0; touch "$TMP/state/fail/uvfail"
add_uv uvgood '{ name = "uvgood" }' 1.0.0 1.1.0
cp "$TMP/uvtools/uvbreak/uv-receipt.toml" "$TMP/orig-receipt"; cp "$TMP/state/venv/uvbreak/freeze" "$TMP/orig-freeze"
out=$(runuv); rc=$?
is "$rc" 1 "uv tool failure exit code: $out"
has "$out" "uvmaj: major biglib 2.0.0 held until 14 days old" "uv tool dependency major not held"
is "$(ver uvmaj biglib)" 1.5.0 "uv tool held major did not take the newest 1.x"
age=$(floor_age "$TMP/state/upgrades.log" uvmaj)
[ "$age" -ge 1209590 ] && [ "$age" -le 1209900 ] && ok || bad "uv tool major ran under a $age s floor, wanted ~1209600"
has "$out" "FAIL: verification of uvbreak failed: uv pip check failed" "uv tool verification failure not reported"
cmp -s "$TMP/state/venv/uvbreak/freeze" "$TMP/orig-freeze" && ok || bad "uv tool freeze not restored"
cmp -s "$TMP/uvtools/uvbreak/uv-receipt.toml" "$TMP/orig-receipt" && ok || bad "uv receipt not restored"
has "$out" "FAIL: uv tool upgrade uvfail: boom resolving uvfail" "uv tool upgrade failure not reported"
has "$out" "UPGRADED uvgood 1.0.0 -> 1.1.0" "a uv tool failure stopped the next tool"
has "$(cat "$TMP/state/notify.log")" "input|uv tool upgrade uvbreak FAILED and was rolled back" "uv tool roll-back not sent to the notify path"
# a named tool only
reset; add_uv one '{ name = "one" }' 1.0.0 1.1.0; add_uv two '{ name = "two" }' 1.0.0 1.1.0
out=$(runuv one)
has "$out" "UPGRADED one" "named uv tool not upgraded"
hasnt "$out" "two" "unnamed uv tool touched"

# 19. uv absent, nothing installed, and the timer gate
out=$(PATH="$TMP/nopipx:/usr/bin:/bin" HOME="$TMP/home2" bash "$UVSCRIPT" 2>&1); rc=$?
{ [ $rc -eq 0 ] && has "$out" "uv: not installed" "no uv message"; } || bad "missing uv exited $rc"
PATH="$TMP/nopipx:/usr/bin:/bin" HOME="$TMP/home2" bash "$UVSCRIPT" --any-installed && bad "--any-installed true without uv" || ok
reset
PATH="$TMP/bin:/usr/bin:/bin" HOME="$TMP/home" bash "$UVSCRIPT" --any-installed && bad "--any-installed true with no uv tools" || ok
add_uv some '{ name = "some" }' 1.0.0 1.0.0
PATH="$TMP/bin:/usr/bin:/bin" HOME="$TMP/home" bash "$UVSCRIPT" --any-installed && ok || bad "--any-installed false with a uv tool"
# tool-update.sh: the timer gate sees uv tools, `uvtools` runs only that pass, and a
# uv-tool-only host passes the all-missing guard
PATH="$TMP/bin:/usr/bin:/bin" HOME="$TMP/home" TOOL_UPDATE_BIN_DIR="$TMP/emptybin" bash "$TOOLS" --any-installed && ok || bad "tool-update.sh gate ignores uv tools"
reset; add_uv viatu '{ name = "viatu" }' 1.0.0 1.1.0
out=$(tu); rc=$?
is "$rc" 0 "uv-tool-only host exit code: $out"
has "$out" "UPGRADED viatu" "tool-update.sh did not run the uv tool pass"
hasnt "$out" "none of the" "all-missing guard fired on a host with uv tools"
reset; add_uv viatu2 '{ name = "viatu2" }' 1.0.0 1.1.0; add_venv ruff ruff 0.17.3 0.17.7
out=$(DRY=1 tu uvtools); rc=$?
{ [ $rc -eq 0 ] && has "$out" "WARN viatu2 behind" "tool-update.sh uvtools did not plan"; } || bad "tool-update.sh uvtools exited $rc"
hasnt "$out" "ruff" "tool-update.sh uvtools ran the pipx pass"
base_set; add_uv failing '{ name = "failing" }' 1.0.0 1.1.0; touch "$TMP/state/fail/failing"
out=$(tu); rc=$?
is "$rc" 1 "uv tool failure not propagated by tool-update.sh"
has "$out" "UPGRADED ruff" "a uv tool failure stopped the pipx pass"


# Fresh-read follow-ups (hov-stack#1498).
# 20. a pre-release to its final release is an upgrade, not a lowering (sort -V ranks 1.0.0rc1
#     above 1.0.0); a real lowering, an epoch change and an unparseable version still are
reset
add_venv rctool rctool 1.0.0 1.0.0; add_dep rctool rcdep 2.0.0rc1 2.0.0; add_dep rctool devdep 3.0.dev2 3.0a1
out=$(run); rc=$?
is "$rc" 0 "pre-release upgrade exit code: $out"
hasnt "$out" "leaving alone" "a pre-release to final was read as a lowering"
has "$out" "UPGRADED rctool 1.0.0 -> 1.0.0 [dependencies: rcdep 2.0.0rc1->2.0.0, devdep 3.0.dev2->3.0a1" "pre-release dependency not upgraded"
reset
add_venv lowerrc lowerrc 1.0.0 1.0.0; add_dep lowerrc ripe 2.0.0 2.0.0rc3
out=$(run)
has "$out" "dependency ripe 2.0.0 is newer than the floor allows (2.0.0rc3), leaving alone" "final to pre-release not read as a lowering"

# 21. a package the resolver proposes to reinstall at the same version is not a change:
#     the tool is current, nothing runs, nothing is rolled back
reset
add_venv reinst reinst 1.0.0 1.0.0; add_dep reinst localwheel 1.0.0 1.0.0; touch "$TMP/state/reinstall/localwheel"
out=$(run); rc=$?
is "$rc" 0 "reinstall-only plan exit code: $out"
has "$out" "reinst: 1.0.0 — current" "a same-version reinstall made the tool look stale"
[ ! -s "$TMP/state/upgrades.log" ] && ok || bad "a same-version reinstall ran an upgrade"
# ...and beside a real change it does not appear in the reported dependencies or fail verification
reset
add_venv reinst2 reinst2 1.0.0 1.1.0; add_dep reinst2 localwheel 1.0.0 1.0.0; touch "$TMP/state/reinstall/localwheel"
out=$(run); rc=$?
is "$rc" 0 "reinstall beside a change exit code: $out"
has "$out" "UPGRADED reinst2 1.0.0 -> 1.1.0" "a same-version reinstall broke verification of a real upgrade"
hasnt "$out" "localwheel" "a same-version reinstall was reported as a change"

# 22. a kill during the apply rolls the venv back, reports it and exits 143
reset
add_venv sleepy sleepy 1.0.0 1.1.0; add_dep sleepy sleepdep 1.0.0 1.1.0; touch "$TMP/state/hang/sleepy"
cp "$TMP/state/venv/sleepy/freeze" "$TMP/orig-freeze"
PATH="$TMP/bin:/usr/bin:/bin" HOME="$TMP/home" PIPX_UPDATE_SKIP_FILE="$SKIP" UV_EXCLUDE_NEWER=2020-01-01T00:00:00Z \
  DRY_RUN=0 bash "$SCRIPT" sleepy >"$TMP/sig.out" 2>&1 &
sigpid=$!
for _ in $(seq 1 60); do [ "$(ver sleepy sleepdep)" = 1.1.0 ] && break; sleep 0.1; done
is "$(ver sleepy sleepdep)" 1.1.0 "the hung upgrade never moved the dependency"
kill -TERM "$sigpid"; wait "$sigpid"; rc=$?
is "$rc" 143 "interrupted upgrade exit code: $(cat "$TMP/sig.out")"
has "$(cat "$TMP/sig.out")" "sleepy upgrade interrupted; rolled back to 1.0.0" "interruption not reported"
cmp -s "$TMP/state/venv/sleepy/freeze" "$TMP/orig-freeze" && ok || bad "interrupted upgrade left the venv moved: $(cat "$TMP/state/venv/sleepy/freeze")"
has "$(cat "$TMP/state/notify.log")" "input|pipx upgrade sleepy was interrupted and rolled back" "interruption not sent to the notify path"

# 23. no tool starts after the run's time budget; the plan form is unaffected
reset
add_venv late late 1.0.0 1.1.0
out=$(PY_ENV_DEADLINE=1 run); rc=$?
is "$rc" 0 "spent budget exit code: $out"
has "$out" "late: 1.0.0 -> 1.1.0 — not started, the run's time budget is spent" "spent budget not reported"
[ ! -s "$TMP/state/upgrades.log" ] && ok || bad "an upgrade started after the budget was spent"
is "$(ver late late)" 1.0.0 "tool changed after the budget was spent"
out=$(DRY=1 PY_ENV_DEADLINE=1 run)
has "$out" "WARN late behind: 1.0.0 -> 1.1.0" "a spent budget hid the plan form"

# 24. a held major beside a dependency uploaded inside the major window: the wider floor
#     would lower that dependency, so the tool is left alone and the message says why
reset
add_venv holdy holdy 1.0.0 1.0.0
add_dep holdy majd 1.0.0 2.0.0; printf '1.5.0' >"$TMP/state/old/majd"
add_dep holdy freshdep 3.0.0 3.0.0; printf '2.9.0' >"$TMP/state/old/freshdep"
add_dep holdy patchd 1.0.0 1.0.1
out=$(run); rc=$?
is "$rc" 0 "held major beside a fresh dependency exit code: $out"
has "$out" "holdy: major majd 2.0.0 held until 14 days old" "the held major was not named"
has "$out" "a held major widens the floor to 14 days, which would lower dependency freshdep 3.0.0 to 2.9.0" "the reason the tool waits was not given"
[ ! -s "$TMP/state/upgrades.log" ] && ok || bad "a plan that lowers a dependency was applied"

# 25. a uv receipt with constraints or overrides is skipped: the plan cannot see them
reset
add_uv constrained '{ name = "constrained" }' 1.0.0 1.1.0
printf '[tool]\nrequirements = [{ name = "constrained" }]\nconstraints = [{ name = "dep", specifier = "<2" }]\nentrypoints = []\n' >"$TMP/uvtools/constrained/uv-receipt.toml"
add_uv overridden '{ name = "overridden" }' 1.0.0 1.1.0
printf '[tool]\nrequirements = [{ name = "overridden" }]\noverrides = [{ name = "dep", specifier = "<2" }]\nentrypoints = []\n' >"$TMP/uvtools/overridden/uv-receipt.toml"
add_uv marked '{ name = "marked" }, { name = "six", marker = "python_full_version >= '"'"'3.9'"'"'" }' 1.0.0 1.1.0
add_uv plaintool '{ name = "plaintool" }' 1.0.0 1.1.0
out=$(runuv); rc=$?
is "$rc" 0 "constrained receipts exit code: $out"
has "$out" "constrained: 1.0.0 — skipped (receipt carries constraints" "constraints receipt not skipped"
has "$out" "overridden: 1.0.0 — skipped (receipt carries overrides" "overrides receipt not skipped"
has "$out" "marked: 1.0.0 — skipped (requirement is not a plain PyPI name: marker)" "marker requirement not skipped"
has "$out" "UPGRADED plaintool" "the plain tool beside them was not upgraded"
hasnt "$(cat "$TMP/state/upgrades.log")" "constrained" "uv tool upgrade ran for a constrained tool"

# 26. the floor `uv tool upgrade` writes into the receipt is not left there: the receipt's own
#     exclude-newer comes back (or goes away), so a later plain upgrade is not capped
reset
add_uv optless '{ name = "optless" }' 1.0.0 1.1.0
add_uv optset '{ name = "optset" }' 1.0.0 1.1.0
printf '\n[tool.options]\nexclude-newer = "2025-01-02T03:04:05Z"\n' >>"$TMP/uvtools/optset/uv-receipt.toml"
out=$(runuv); rc=$?
is "$rc" 0 "receipt restore exit code: $out"
has "$out" "UPGRADED optless" "optless not upgraded"
hasnt "$(cat "$TMP/uvtools/optless/uv-receipt.toml")" "exclude-newer" "the floor stayed in a receipt that had none"
has "$(cat "$TMP/uvtools/optset/uv-receipt.toml")" 'exclude-newer = "2025-01-02T03:04:05Z"' "the receipt's own exclude-newer was not restored"
is "$(grep -c 'exclude-newer' "$TMP/uvtools/optset/uv-receipt.toml")" 1 "exclude-newer appears more than once"

# 27. python3 too old to read receipts: the gate lets the run through, and the run fails loudly
mkdir -p "$TMP/badpy"; printf '#!/bin/sh\nexit 1\n' >"$TMP/badpy/python3"; chmod +x "$TMP/badpy/python3"
reset; add_uv needs_py '{ name = "needs_py" }' 1.0.0 1.1.0
PATH="$TMP/badpy:$TMP/bin:/usr/bin:/bin" HOME="$TMP/home" bash "$UVSCRIPT" --any-installed >/dev/null 2>&1; rc=$?
is "$rc" 2 "--any-installed with unreadable receipts"
PATH="$TMP/badpy:$TMP/bin:/usr/bin:/bin" HOME="$TMP/home" TOOL_UPDATE_BIN_DIR="$TMP/emptybin" bash "$TOOLS" --any-installed >/dev/null 2>&1 && ok || bad "tool-update.sh gate hides a uv pass that cannot read its receipts"
out=$(PATH="$TMP/badpy:$TMP/bin:/usr/bin:/bin" HOME="$TMP/home" TOOL_UPDATE_BIN_DIR="$TMP/emptybin" TOOL_UPDATE_BACKUP_DIR="$TMP/bk" DRY_RUN=0 bash "$TOOLS" uvtools 2>&1); rc=$?
is "$rc" 1 "tool-update.sh with unreadable receipts exit code: $out"
has "$out" "FAIL: could not read" "unreadable receipts not reported by the run"

# 28. a warning python prints beside the version is not part of the version
cat >"$TMP/warnpy" <<'EOF'
#!/usr/bin/env bash
echo "DeprecationWarning: something old" >&2
echo "4.5.6"
EOF
chmod +x "$TMP/warnpy"
is "$(. "$TMP/scripts/lib/py-env-upgrade.sh"; env_version "$TMP/warnpy" anything)" 4.5.6 "a python warning ended up in the version"
printf '#!/usr/bin/env bash\necho "PackageNotFoundError: nope" >&2\nexit 1\n' >"$TMP/failpy"; chmod +x "$TMP/failpy"
out=$(. "$TMP/scripts/lib/py-env-upgrade.sh"; env_version "$TMP/failpy" anything); rc=$?
{ [ $rc -ne 0 ] && has "$out" "PackageNotFoundError" "a failed lookup lost its message"; } || bad "a failed lookup returned success"

# 29. the apply goes through uv, so a tool pipx holds back or installs its own way is skipped
# untouched; plain injected packages and extras are planned and applied with their tool
reset
MAIN_EXTRA=',"pinned":true' add_venv pinnedtool pinnedtool 1.0.0 1.1.0
MAIN_EXTRA=',"lock_file":"/x/pylock.toml"' add_venv lockedtool lockedtool 1.0.0 1.1.0
MAIN_EXTRA=',"pip_args":["--index-url","https://example.test/simple"]' add_venv argtool argtool 1.0.0 1.1.0
MAIN_EXTRA=',"cooldown_days":7' add_venv cooltool cooltool 1.0.0 1.1.0
META_EXTRA=',"injected_packages":{"ext":{"package_or_url":"git+https://example.test/ext","package_version":"0.1"}}' \
  add_venv urlinj urlinj 1.0.0 1.1.0
META_EXTRA=',"injected_packages":{"six":{"package_or_url":"six","package_version":"1.0","pip_args":["--pre"]}}' \
  add_venv arginj arginj 1.0.0 1.1.0
META_EXTRA=',"injected_packages":{"six":{"package_or_url":"six","package_version":"1.0","cooldown_days":7}}' \
  add_venv coolinj coolinj 1.0.0 1.1.0
held="pinnedtool lockedtool argtool cooltool urlinj arginj coolinj"
for t in $held; do cp "$TMP/state/venv/$t/freeze" "$TMP/orig-$t"; done
out=$(run); rc=$?
is "$rc" 0 "held-back tools exit code: $out"
has "$out" "pinnedtool: 1.0.0 — skipped (pinned with pipx pin)" "a pipx pin was not honored"
has "$out" "lockedtool: 1.0.0 — skipped (installed from a lock file)" "a lock-file install was not skipped"
has "$out" "argtool: 1.0.0 — skipped (installed with pip args this script does not pass to uv)" "recorded pip args were bypassed"
has "$out" "cooltool: 1.0.0 — skipped (given its own pipx cooldown)" "a tool's own pipx cooldown was bypassed"
has "$out" "urlinj: 1.0.0 — skipped (an injected package is not a plain PyPI requirement)" "a URL injection was not skipped"
has "$out" "arginj: 1.0.0 — skipped (injected six is installed with pip args this script does not pass to uv)" "an injected package's own pip args were bypassed"
has "$out" "coolinj: 1.0.0 — skipped (injected six is given its own pipx cooldown)" "an injected package's own pipx cooldown was bypassed"
for t in $held; do cmp -s "$TMP/state/venv/$t/freeze" "$TMP/orig-$t" && ok || bad "held-back $t was changed: $(cat "$TMP/state/venv/$t/freeze")"; done
is "$(cat "$TMP/state/uv.log")" "" "a held-back tool reached uv"
is "$(cat "$TMP/state/pipx.log")" "" "a held-back tool reached pipx upgrade"

reset
META_EXTRA=',"injected_packages":{"injdep":{"package_or_url":"injdep","package_version":"1.0.0"}}' add_venv injtool injtool 1.0.0
add_dep injtool injdep 1.0.0 1.1.0
add_venv xtool 'xtool[cli]' 1.0.0 1.1.0
out=$(run injtool xtool); rc=$?
is "$rc" 0 "injected and extras exit code: $out"
has "$out" "UPGRADED injtool 1.0.0 -> 1.0.0 [dependencies: injdep 1.0.0->1.1.0]" "an injected package was not upgraded with its tool"
is "$(ver injtool injdep)" 1.1.0 "the injected package did not move"
has "$(cat "$TMP/state/uv.log")" "injtool injdep exclude=" "the plan and apply did not resolve the injected package with its tool"
has "$(cat "$TMP/state/pipx.log")" "upgrade --include-injected injtool" "pipx did not record the injected package's upgrade"
has "$(cat "$TMP/state/uv.log")" "xtool[cli] exclude=" "the tool's extras were dropped from the plan and apply"
has "$out" "UPGRADED xtool 1.0.0 -> 1.1.0" "a tool with extras was not upgraded"

# pipx pin --injected-only: as pipx upgrade does, the tool moves and the pinned injected
# package is held at its installed version (the fake uv does not resolve, so the request is
# what is checked; real uv honours the ==)
reset
META_EXTRA=',"injected_packages":{"six":{"package_or_url":"six","package_version":"1.0","pinned":true},"plug":{"package_or_url":"plug","package_version":"2.0","pinned":false}}' \
  add_venv pininj pininj 1.0.0 1.1.0
add_dep pininj six 1.0; add_dep pininj plug 2.0
out=$(run pininj); rc=$?
is "$rc" 0 "pinned injected exit code: $out"
has "$out" "UPGRADED pininj 1.0.0 -> 1.1.0" "a pin on an injected package held back the tool itself"
has "$(cat "$TMP/state/uv.log")" "pininj plug six==1.0 exclude=" "the pinned injected package was not held at its version, or an unpinned one was"
has "$(cat "$TMP/state/pipx.log")" "upgrade --include-injected pininj" "pipx did not run its own upgrade, which skips the pinned package"

# the hold is the venv's version, not pipx's record, which can lag it (a rollback, a hand
# install with pipx runpip); a record of 1.0 with 1.2 installed must not ask uv to lower it
reset
META_EXTRA=',"injected_packages":{"six":{"package_or_url":"six","package_version":"1.0","pinned":true},"dep":{"package_or_url":"dep[x]","package_version":"3.0","pinned":true}}' \
  add_venv pinlag pinlag 1.0.0 1.1.0
add_dep pinlag six 1.2; add_dep pinlag dep 3.0
out=$(run pinlag); rc=$?
is "$rc" 0 "lagging pin record exit code: $out"
has "$out" "UPGRADED pinlag 1.0.0 -> 1.1.0" "a pin record behind the venv held back the tool"
has "$(cat "$TMP/state/uv.log")" "pinlag six==1.2 dep[x]==3.0 exclude=" "the pin was held at pipx's record instead of the installed version, or a second pin or its extras were lost"

# with no interpreter the tool is reported as that, not as an unread pin
reset
META_EXTRA=',"injected_packages":{"six":{"package_or_url":"six","package_version":"1.0","pinned":true}}' \
  add_venv pinnopy pinnopy 1.0.0 1.1.0
add_dep pinnopy six 1.0
rm "$TMP/venvs/pinnopy/bin/python"
out=$(run pinnopy); rc=$?
has "$out" "pinnopy: 1.0.0 — skipped (no interpreter at" "a missing interpreter was reported as an unread pin"

# a pinned injected package whose version cannot be read leaves the whole tool alone
reset
META_EXTRA=',"injected_packages":{"six":{"package_or_url":"six","package_version":"1.0","pinned":true}}' \
  add_venv pingone pingone 1.0.0 1.1.0
out=$(run pingone); rc=$?
is "$rc" 0 "unreadable pin exit code: $out"
has "$out" "pingone: 1.0.0 — skipped (injected six is pinned with pipx pin, and its installed version could not be read)" "a pin with no readable version was not reported"
is "$(cat "$TMP/state/uv.log" 2>/dev/null)" "" "a tool with an unreadable pin reached uv"
is "$(ver pingone pingone)" 1.0.0 "a tool with an unreadable pin was changed"

# 30. pipx failing after uv moved the venv rolls back the venv and pipx's record both
reset
add_venv pf pf 1.0.0 1.1.0; add_dep pf pfdep 1.0.0 1.1.0; touch "$TMP/state/pipxfail/pf"
cp "$TMP/state/venv/pf/freeze" "$TMP/orig-freeze"; cp "$TMP/venvs/pf/pipx_metadata.json" "$TMP/orig-meta"
out=$(run pf); rc=$?
is "$rc" 1 "failed pipx step exit code: $out"
has "$(cat "$TMP/state/upgrades.log")" "pf exclude=" "uv never moved the venv, so the case is not the one under test"
has "$out" "pipx could not upgrade pf" "the pipx step's own error was not shown"
has "$out" "rolled back to 1.0.0" "a failed pipx step after the uv install was not rolled back"
cmp -s "$TMP/state/venv/pf/freeze" "$TMP/orig-freeze" && ok || bad "the venv stayed moved after the pipx step failed: $(cat "$TMP/state/venv/pf/freeze")"
cmp -s "$TMP/venvs/pf/pipx_metadata.json" "$TMP/orig-meta" && ok || bad "pipx's record was not restored after the pipx step failed"
has "$(cat "$TMP/state/notify.log")" "input|pipx upgrade pf FAILED and was rolled back" "the failed pipx step was not sent to the notify path"

# 31. the opt-in smoke check (tool-smoke overlay file)
# smoke_bin BIN BADVER MODE: replace a venv's console script. It logs cwd, stdin size, args and
# the first word of PATH to state/smoke.log. MODE: version (fails with an ImportError once
# the tool's own package reaches BADVER, as a dependency upgrade that removes an API does),
# always (always fails), hang (sleeps once the package reaches BADVER), slow (sleeps 3 s).
smoke_bin() {
  local bin=$1 name; name=$(basename "$(dirname "$(dirname "$bin")")")
  cat >"$bin" <<EOF
#!/usr/bin/env bash
echo "cwd=\$PWD stdin=\$(cat | wc -c) path=\${PATH%%:*} args=\$* n=\$#" >>"\$FAKE_TMP/state/smoke.log"
v=\$(sed -n '1s/.*==//p' "\$FAKE_TMP/state/venv/$name/freeze")
case "$3" in
  always) echo "Traceback noise"; echo "ImportError: always broken"; exit 1 ;;
  hang) [ "\$v" = "$2" ] && sleep 5; exit 0 ;;
  slow) sleep 3; exit 0 ;;
  *) [ "\$v" = "$2" ] && { echo "Traceback" >&2; echo "ImportError: cannot import name 'Markup' from 'jinja2'" >&2; exit 1; }; echo "ok \$v"; exit 0 ;;
esac
EOF
  chmod +x "$bin"
}
SMOKEFILE=$TMP/tool-smoke
smoke_log() { cat "$TMP/state/smoke.log" 2>/dev/null; }

# 31a. passes before and after: UPGRADED; runs twice, from the venv's bin, stdin empty, away from the cwd
base_set; : >"$TMP/state/smoke.log"
printf '# the smoke list\n   # ruff ruff --bad\n\nruff ruff --version\n' >"$SMOKEFILE"
smoke_bin "$TMP/venvs/ruff/bin/ruff" 9.9.9 version
printf '#!/usr/bin/env bash\necho decoy >>"$FAKE_TMP/state/decoy.log"; exit 1\n' >"$TMP/bin/ruff"; chmod +x "$TMP/bin/ruff"
out=$(run ruff); rc=$?
is "$rc" 0 "smoke pass exit code: $out"
has "$out" "UPGRADED ruff 0.17.3 -> 0.17.7" "a passing smoke blocked the upgrade"
hasnt "$out" "smoke" "a passing smoke printed something"
is "$(smoke_log | wc -l)" 2 "smoke did not run exactly before and after"
has "$(smoke_log | head -1)" "stdin=0 path=$TMP/venvs/ruff/bin args=--version" "smoke ran with stdin, PATH or args wrong"
case $(smoke_log | head -1) in *"cwd=$PWD "*|*"cwd=$TMP/home "*) bad "smoke ran in the caller's directory" ;; *) ok ;; esac
[ ! -e "$TMP/state/decoy.log" ] && ok || bad "a ruff on the caller's PATH beat the venv's"
rm -f "$TMP/bin/ruff"

# 31b. passes before, fails after: FAIL names the tool, argv and last line; venv back to its freeze
base_set; : >"$TMP/state/smoke.log"
smoke_bin "$TMP/venvs/ruff/bin/ruff" 0.17.7 version
cp "$TMP/state/venv/ruff/freeze" "$TMP/orig-freeze"; cp "$TMP/venvs/ruff/pipx_metadata.json" "$TMP/orig-meta"
out=$(run); rc=$?
is "$rc" 1 "smoke failure exit code: $out"
has "$out" "FAIL: verification of ruff failed: smoke check failed: ruff ruff --version: ImportError: cannot import name 'Markup' from 'jinja2'; rolled back to 0.17.3" "smoke failure line"
cmp -s "$TMP/state/venv/ruff/freeze" "$TMP/orig-freeze" && ok || bad "venv not back to its pre-upgrade freeze: $(cat "$TMP/state/venv/ruff/freeze")"
cmp -s "$TMP/venvs/ruff/pipx_metadata.json" "$TMP/orig-meta" && ok || bad "pipx record not restored after a smoke failure"
has "$out" "UPGRADED claude-swap" "an unlisted tool was held by another tool's smoke"
has "$(cat "$TMP/state/notify.log")" "input|pipx upgrade ruff FAILED and was rolled back (verification of ruff failed: smoke check failed" "smoke failure not sent to the notify path"
is "$(smoke_log | wc -l)" 2 "the unlisted tools ran a smoke, or the listed one did not run twice"

# 31c. already failing before the upgrade: WARN, no rollback, not run after
base_set; : >"$TMP/state/smoke.log"
smoke_bin "$TMP/venvs/ruff/bin/ruff" 0.17.7 always
out=$(run); rc=$?
is "$rc" 0 "pre-broken smoke exit code: $out"
has "$out" "WARN ruff already fails its smoke check (ruff --version: ImportError: always broken); not held to it after the upgrade" "pre-broken smoke not reported"
has "$out" "UPGRADED ruff 0.17.3 -> 0.17.7" "a smoke that failed before blocked the upgrade"
is "$(smoke_log | wc -l)" 1 "a smoke that failed before was run again after"

# 31d. unlisted tool: its console script is never run, however broken
base_set; : >"$TMP/state/smoke.log"
smoke_bin "$TMP/venvs/claude-swap/bin/claude-swap" 0.0.0 always
out=$(run claude-swap); rc=$?
is "$rc" 0 "unlisted tool exit code: $out"
has "$out" "UPGRADED claude-swap" "an unlisted tool was held"
is "$(smoke_log)" "" "an unlisted tool's console script was run"
rm -f "$SMOKEFILE"
base_set; : >"$TMP/state/smoke.log"
out=$(run ruff); is "$?" 0 "no tool-smoke file exit code"
has "$out" "UPGRADED ruff" "a missing tool-smoke file broke the run"
is "$(smoke_log)" "" "a console script ran with no tool-smoke file"

# 31e. a smoke that hangs after the upgrade is cut off by the timeout and rolled back
base_set; : >"$TMP/state/smoke.log"
printf 'ruff ruff --version\n' >"$SMOKEFILE"
smoke_bin "$TMP/venvs/ruff/bin/ruff" 0.17.7 hang
out=$(SMOKE_TIMEOUT=1 run ruff); rc=$?
is "$rc" 1 "hung smoke exit code: $out"
has "$out" "smoke check failed: ruff ruff --version: timed out after 1s; rolled back to 0.17.3" "hung smoke not cut off"

# 31f. names match like the skip file; the argv is split like a shell would, never evaluated
base_set; : >"$TMP/state/smoke.log"
printf "odd.name Odd_Name --flag 'two words' \"q\\\\\"x\" \$(touch %s/evaluated) *\n" "$TMP" >"$SMOKEFILE"
smoke_bin "$TMP/venvs/Odd_Name/bin/Odd_Name" 9.9.9 version
out=$(run Odd_Name); rc=$?
has "$out" "UPGRADED Odd_Name" "a differently spelled name did not match: $out"
has "$(smoke_log | head -1)" "args=--flag two words q\"x \$(touch $TMP/evaluated) *" "argv not split shell-word-wise and left literal"
[ ! -e "$TMP/evaluated" ] && ok || bad "a command substitution in the argv was evaluated"

# 31g. malformed lines: WARN and no smoke, the upgrade goes ahead
base_set; : >"$TMP/state/smoke.log"
printf 'ruff\nclaude-swap claude-swap --version "unbalanced\n' >"$SMOKEFILE"
smoke_bin "$TMP/venvs/ruff/bin/ruff" 0.17.7 version
smoke_bin "$TMP/venvs/claude-swap/bin/claude-swap" 1.6.0 version
out=$(run); rc=$?
is "$rc" 0 "malformed smoke line exit code: $out"
has "$out" "WARN ruff: $SMOKEFILE: no argv after the tool name; no smoke check" "name without argv not reported"
has "$out" "WARN claude-swap: $SMOKEFILE: unparsable argv (No closing quotation); no smoke check" "unbalanced quote not reported"
has "$out" "UPGRADED ruff" "a malformed smoke line held the tool"
has "$out" "UPGRADED claude-swap" "an unparsable smoke line held the tool"
is "$(smoke_log)" "" "a malformed line ran a smoke"

# 31h. the uv tool pass uses the same file and check
reset; : >"$TMP/state/smoke.log"
add_uv uvt '{ name = "uvt" }' 1.0.0 1.1.0
printf 'uvt uvt --version\n' >"$SMOKEFILE"
smoke_bin "$TMP/uvtools/uvt/bin/uvt" 9.9.9 version
out=$(runuv); rc=$?
is "$rc" 0 "uv smoke pass exit code: $out"
has "$out" "UPGRADED uvt 1.0.0 -> 1.1.0" "uv tool with a passing smoke not upgraded"
is "$(smoke_log | wc -l)" 2 "uv smoke did not run before and after"
reset; : >"$TMP/state/smoke.log"
add_uv uvt '{ name = "uvt" }' 1.0.0 1.1.0
smoke_bin "$TMP/uvtools/uvt/bin/uvt" 1.1.0 version
cp "$TMP/state/venv/uvt/freeze" "$TMP/orig-freeze"
out=$(runuv); rc=$?
is "$rc" 1 "uv smoke failure exit code: $out"
has "$out" "FAIL: verification of uvt failed: smoke check failed: uvt uvt --version: ImportError: cannot import name 'Markup' from 'jinja2'; rolled back to 1.0.0" "uv smoke failure line"
cmp -s "$TMP/state/venv/uvt/freeze" "$TMP/orig-freeze" && ok || bad "uv venv not rolled back after a smoke failure"

# 31i. an empty word survives at any position, and a # inside a word is not a comment
base_set; : >"$TMP/state/smoke.log"
printf 'ruff ruff --x ""\nclaude-swap claude-swap --url=http://h/#frag "" y\n' >"$SMOKEFILE"
smoke_bin "$TMP/venvs/ruff/bin/ruff" 9.9.9 version
smoke_bin "$TMP/venvs/claude-swap/bin/claude-swap" 9.9.9 version
out=$(run ruff claude-swap); rc=$?
is "$rc" 0 "empty word exit code: $out"
has "$(smoke_log)" "args=--x  n=2" "a trailing empty word was dropped"
has "$(smoke_log)" "args=--url=http://h/#frag  y n=3" "a # inside a word truncated the argv, or an empty word in the middle was dropped"

# 31j. the timeout holds when the command leaves a detached child behind, and says "timed out" only when timeout fired
base_set
printf 'ruff ruff --version\n' >"$SMOKEFILE"
cat >"$TMP/venvs/ruff/bin/ruff" <<EOF
#!/usr/bin/env bash
v=\$(sed -n '1s/.*==//p' "\$FAKE_TMP/state/venv/ruff/freeze")
[ "\$v" = 0.17.7 ] && { setsid sleep 8 & sleep 30; }
exit 0
EOF
chmod +x "$TMP/venvs/ruff/bin/ruff"
t0=$(date +%s); out=$(SMOKE_TIMEOUT=1 run ruff); rc=$?; t1=$(date +%s)
is "$rc" 1 "detached child exit code: $out"
has "$out" "smoke check failed: ruff ruff --version: timed out after 1s; rolled back to 0.17.3" "detached child case not reported as a timeout"
[ $((t1 - t0)) -le 6 ] && ok || bad "a detached child held the step for $((t1 - t0)) s past a 1 s timeout"
# the tool's own exit 124 is not a timeout
base_set
cat >"$TMP/venvs/ruff/bin/ruff" <<EOF
#!/usr/bin/env bash
v=\$(sed -n '1s/.*==//p' "\$FAKE_TMP/state/venv/ruff/freeze")
[ "\$v" = 0.17.7 ] && { echo "my own failure"; exit 124; }
exit 0
EOF
out=$(run ruff); rc=$?
has "$out" "smoke check failed: ruff ruff --version: my own failure; rolled back" "the tool's own exit 124 was not reported as its own failure"
hasnt "$out" "timed out" "the tool's own exit 124 was called a timeout"
# a command that ignores TERM and is killed is a timeout too
base_set
cat >"$TMP/venvs/ruff/bin/ruff" <<EOF
#!/usr/bin/env bash
v=\$(sed -n '1s/.*==//p' "\$FAKE_TMP/state/venv/ruff/freeze")
[ "\$v" = 0.17.7 ] && { trap '' TERM; while :; do sleep 1; done; }
exit 0
EOF
out=$(SMOKE_TIMEOUT=1 run ruff); rc=$?
has "$out" "smoke check failed: ruff ruff --version: timed out after 1s; rolled back" "a TERM-ignoring command killed by the grace timer was not reported as a timeout"

# 31k. argv[0] must be in the venv's bin; an option cannot be argv[0]; a BOM does not hide the first line
base_set; : >"$TMP/state/smoke.log"
printf '#!/usr/bin/env bash\necho decoy >>"$FAKE_TMP/state/decoy.log"; exit 0\n' >"$TMP/bin/ghost"; chmod +x "$TMP/bin/ghost"
printf 'ruff ghost --version\nclaude-swap --version\n' >"$SMOKEFILE"
out=$(run); rc=$?
is "$rc" 0 "missing argv[0] exit code: $out"
has "$out" "WARN ruff: $SMOKEFILE: ghost is not an executable in the venv's bin; no smoke check" "a command missing from the venv was not reported"
has "$out" "WARN claude-swap: $SMOKEFILE: argv starts with an option, not a command; no smoke check" "an option as argv[0] was not reported"
has "$out" "UPGRADED ruff" "a smoke line with a missing command held the tool"
[ ! -e "$TMP/state/decoy.log" ] && ok || bad "the host's ghost ran in place of the venv's"
rm -f "$TMP/bin/ghost"
base_set; : >"$TMP/state/smoke.log"
printf '\xef\xbb\xbfruff ruff --version\n' >"$SMOKEFILE"
smoke_bin "$TMP/venvs/ruff/bin/ruff" 9.9.9 version
out=$(run ruff)
is "$(smoke_log | wc -l)" 2 "a byte order mark hid the first line of the file"

# 31l. TOOL_SMOKE_TIMEOUT must be a positive integer, else 30 with a warning
for bad_secs in 0 abc -1 2.5 007; do
  base_set; : >"$TMP/state/smoke.log"
  printf 'ruff ruff --version\n' >"$SMOKEFILE"
  smoke_bin "$TMP/venvs/ruff/bin/ruff" 9.9.9 version
  out=$(SMOKE_TIMEOUT=$bad_secs run ruff); rc=$?
  has "$out" "WARN TOOL_SMOKE_TIMEOUT '$bad_secs' is not a positive integer; using 30" "timeout '$bad_secs' accepted"
  has "$out" "UPGRADED ruff" "timeout '$bad_secs' stopped the upgrade"
done
base_set; printf 'ruff ruff --version\n' >"$SMOKEFILE"; smoke_bin "$TMP/venvs/ruff/bin/ruff" 9.9.9 version
out=$(SMOKE_TIMEOUT=7 run ruff); hasnt "$out" "TOOL_SMOKE_TIMEOUT" "a valid timeout was warned about"

# 31m. a TERM during the smoke run before the upgrade removes the snapshot and exits 143
base_set; : >"$TMP/state/smoke.log"; rm -rf "$TMP/tmpdir"; mkdir "$TMP/tmpdir"
printf 'ruff ruff --version\n' >"$SMOKEFILE"
smoke_bin "$TMP/venvs/ruff/bin/ruff" 9.9.9 slow
PATH="$TMP/bin:/usr/bin:/bin" HOME="$TMP/home" TMPDIR="$TMP/tmpdir" PIPX_UPDATE_SKIP_FILE="$SKIP" TOOL_SMOKE_FILE="$SMOKEFILE" \
  UV_EXCLUDE_NEWER=2020-01-01T00:00:00Z DRY_RUN=0 bash "$SCRIPT" ruff >"$TMP/term.out" 2>&1 &
tpid=$!
for _ in $(seq 1 50); do [ -s "$TMP/state/smoke.log" ] && break; sleep 0.1; done
kill -TERM "$tpid"; wait "$tpid"; rc=$?
is "$rc" 143 "a TERM during the first smoke run exit code"
is "$(find "$TMP/tmpdir" -mindepth 1 | wc -l)" 0 "a TERM during the first smoke run left its snapshot behind"
has "$(cat "$TMP/term.out")" "FAIL: ruff upgrade interrupted; rolled back to 0.17.3" "an interrupted first smoke run not reported"
is "$(ver ruff ruff)" 0.17.3 "an interrupted first smoke run changed the venv"
rm -f "$SMOKEFILE"; unset SMOKEFILE

echo "pipx-update and uv-tool-update: $pass passed, $fail failed"
[ "$fail" -eq 0 ]
