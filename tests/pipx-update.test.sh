#!/usr/bin/env bash
# Tests for scripts/pipx-update.sh and its hook in tool-update.sh.
#
# pipx, uv and each venv's python are fakes on PATH; the real host's pipx is never
# touched. The fake uv answers a dry run from a per-package target file and records the
# UV_EXCLUDE_NEWER it was given, so the floor is checked where it is enforced.
set -uo pipefail

REPO=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
SCRIPT=$REPO/scripts/pipx-update.sh
TOOLS=$REPO/scripts/tool-update.sh
TMP=$(mktemp -d) || exit 1
trap 'rm -rf "$TMP"' EXIT

pass=0 fail=0
ok()  { pass=$((pass + 1)); }
bad() { fail=$((fail + 1)); echo "FAIL: $*" >&2; }
has() { case $1 in *"$2"*) ok ;; *) bad "$3 (wanted '$2' in: $1)" ;; esac; }
hasnt() { case $1 in *"$2"*) bad "$3 (found '$2' in: $1)" ;; *) ok ;; esac; }

mkdir -p "$TMP/bin" "$TMP/venvs" "$TMP/state/ver" "$TMP/state/target" "$TMP/state/fail" "$TMP/home" "$TMP/emptybin"

# add_venv NAME SPEC VERSION [TARGET]: one venv with a fake interpreter. The interpreter
# prints the version in state/ver/<pkg> for the importlib call the script makes.
VENV_JSON=""
add_venv() {
  local name=$1 spec=$2 ver=$3 target=${4:-} pkg=${2%%[*}
  case $pkg in */*|*@*|*=*) pkg=$name ;; esac
  mkdir -p "$TMP/venvs/$name/bin"
  printf '#!/usr/bin/env bash\ncat "%s/state/ver/${@: -1}"\n' "$TMP" >"$TMP/venvs/$name/bin/python"
  chmod +x "$TMP/venvs/$name/bin/python"
  printf '%s' "$ver" >"$TMP/state/ver/$pkg"
  rm -f "$TMP/state/target/$pkg"
  [ -n "$target" ] && printf '%s' "$target" >"$TMP/state/target/$pkg"
  VENV_JSON="${VENV_JSON}${VENV_JSON:+,}\"$name\":{\"metadata\":{\"main_package\":{\"package_or_url\":\"$spec\",\"package_version\":\"$ver\"}}}"
  printf '{"venvs":{%s}}' "$VENV_JSON" >"$TMP/state/list.json"
}

# The fake pipx "installs" by copying the target version over the current one.
cat >"$TMP/bin/pipx" <<EOF
#!/usr/bin/env bash
case "\$1" in
  list) cat "$TMP/state/list.json" ;;
  environment) echo "$TMP/venvs" ;;
  upgrade)
    echo "\$2 exclude=\${UV_EXCLUDE_NEWER:-} backend=\${PIPX_DEFAULT_BACKEND:-}" >>"$TMP/state/upgrades.log"
    [ -e "$TMP/state/fail/\$2" ] && { echo "boom resolving \$2" >&2; exit 1; }
    [ -e "$TMP/state/noland/\$2" ] && exit 0
    cp "$TMP/state/target/\$2" "$TMP/state/ver/\$2" ;;
  *) exit 2 ;;
esac
EOF
cat >"$TMP/bin/uv" <<EOF
#!/usr/bin/env bash
pkg=\${@: -1}
echo "\$pkg exclude=\${UV_EXCLUDE_NEWER:-}" >>"$TMP/state/uv.log"
[ -e "$TMP/state/fail/uv-\$pkg" ] && { echo "error: network unreachable" >&2; exit 2; }
echo "Resolved 1 package in 1ms"
t=\$(cat "$TMP/state/target/\$pkg" 2>/dev/null)
c=\$(cat "$TMP/state/ver/\$pkg")
if [ -n "\$t" ] && [ "\$t" != "\$c" ]; then
  echo "Would install 1 package"; echo " - \$pkg==\$c"; echo " + \$pkg==\$t"; echo " + some-dep==9.9.9"
else
  echo "Would make no changes"
fi
EOF
printf '#!/usr/bin/env bash\nexit 1\n' >"$TMP/bin/gh"
chmod +x "$TMP/bin/pipx" "$TMP/bin/uv" "$TMP/bin/gh"

SKIP="$TMP/skiplist"
printf '# held back: a live job runs this venv\nBittensor_CLI  # trailing\n' >"$SKIP"

base_set() {
  VENV_JSON=""
  rm -rf "$TMP/state/fail" "$TMP/state/noland"; mkdir -p "$TMP/state/fail" "$TMP/state/noland"
  : >"$TMP/state/upgrades.log"; : >"$TMP/state/uv.log"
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
  PATH="$TMP/bin:/usr/bin:/bin" HOME="$TMP/home" PIPX_UPDATE_SKIP_FILE="$SKIP" \
  DRY_RUN="${DRY:-0}" bash "$SCRIPT" "$@" 2>&1
}

# 1. plan form: reports current -> target, flags a major jump, changes nothing
base_set
out=$(DRY=1 run)
has "$out" "WARN ruff behind: 0.17.3 -> 0.17.7" "plan lacks ruff line"
has "$out" "claude-swap behind: 0.29.0 -> 1.6.0 MAJOR" "plan did not flag the major jump"
hasnt "$out" "ruff behind: 0.17.3 -> 0.17.7 MAJOR" "minor jump flagged as major"
[ ! -s "$TMP/state/upgrades.log" ] && ok || bad "plan form ran pipx upgrade"
[ "$(cat "$TMP/state/ver/ruff")" = 0.17.3 ] && ok || bad "plan form changed a version"

# 2. the floor reaches the resolver: RFC 3339, about 3 days back
ts=$(sed -n 's/^ruff exclude=//p' "$TMP/state/uv.log" | head -1)
case $ts in [0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]Z) ok ;; *) bad "floor is not RFC 3339: '$ts'" ;; esac
age=$(( $(date -u +%s) - $(date -u -d "$ts" +%s) ))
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
[ $rc -eq 0 ] && ok || bad "clean apply exited $rc: $out"
has "$out" "UPGRADED ruff 0.17.3 -> 0.17.7" "ruff not upgraded"
has "$out" "UPGRADED claude-swap 0.29.0 -> 1.6.0 MAJOR" "major upgrade not marked"
log=$(cat "$TMP/state/upgrades.log")
has "$log" "ruff exclude=2" "upgrade ran without the floor"
has "$log" "backend=uv" "upgrade not on the uv backend"
hasnt "$log" "bittensor-cli" "skipped tool was upgraded"
hasnt "$log" "hmz" "git-installed tool was upgraded"
hasnt "$log" "fresh" "tool ahead of the floor was upgraded"
[ "$(cat "$TMP/state/ver/bittensor-cli")" = 9.23.2 ] && ok || bad "skipped tool changed version"

# 6. one failure does not stop the rest; exit 1
base_set; touch "$TMP/state/fail/claude-swap"
out=$(run); rc=$?
[ $rc -eq 1 ] && ok || bad "a failed upgrade exited $rc, wanted 1"
has "$out" "FAIL: pipx upgrade claude-swap: boom resolving claude-swap" "failure not reported"
has "$out" "UPGRADED ruff" "tool before the failure not upgraded"
has "$out" "UPGRADED Odd_Name" "tool after the failure skipped"

# 7. a failing SKIPPED tool and an unresolvable target both leave exit 0
base_set; touch "$TMP/state/fail/bittensor-cli" "$TMP/state/fail/uv-ruff"
out=$(run); rc=$?
[ $rc -eq 0 ] && ok || bad "skipped failure or unresolved target exited $rc: $out"
has "$out" "ruff: 0.17.3 (target unknown: error: network unreachable); leaving in place" "resolver failure not reported"
has "$out" "UPGRADED claude-swap" "others did not proceed after a resolver failure"

# 8. an upgrade that did not land counts as failed
base_set; mkdir -p "$TMP/state/noland"; touch "$TMP/state/noland/ruff"
out=$(run ruff); rc=$?
[ $rc -eq 1 ] && ok || bad "unlanded upgrade exited $rc: $out"
has "$out" "after upgrade ruff reports '0.17.3', expected 0.17.7" "unlanded upgrade not caught"

# 9. missing tools
mkdir -p "$TMP/nopipx" "$TMP/onlypipx"
out=$(PATH="$TMP/nopipx:/usr/bin:/bin" HOME="$TMP/home" bash "$SCRIPT" 2>&1); rc=$?
{ [ $rc -eq 0 ] && has "$out" "pipx: not installed" "no pipx message"; } || bad "missing pipx exited $rc"
cp "$TMP/bin/pipx" "$TMP/onlypipx/pipx"
out=$(PATH="$TMP/onlypipx:/usr/bin:/bin" HOME="$TMP/home" bash "$SCRIPT" 2>&1); rc=$?
{ [ $rc -eq 1 ] && has "$out" "uv not found" "no uv message"; } || bad "missing uv exited $rc: $out"
PATH="$TMP/bin:/usr/bin:/bin" bash "$SCRIPT" --any-installed && ok || bad "--any-installed false with venvs"

# 10. tool-update.sh runs the pass, carries its exit code, and skips the all-missing
#        guard on a host that has pipx tools but none of the table's
tu() {
  PATH="$TMP/bin:/usr/bin:/bin" HOME="$TMP/home" PIPX_UPDATE_SKIP_FILE="$SKIP" \
  TOOL_UPDATE_BIN_DIR="$TMP/emptybin" TOOL_UPDATE_BACKUP_DIR="$TMP/bk" \
  DRY_RUN="${DRY:-0}" bash "$TOOLS" "$@" 2>&1
}
base_set
out=$(tu); rc=$?
[ $rc -eq 0 ] && ok || bad "pipx-only host exited $rc: $out"
has "$out" "UPGRADED ruff" "tool-update.sh did not run the pipx pass"
hasnt "$out" "none of the" "all-missing guard fired on a host with pipx tools"
base_set; touch "$TMP/state/fail/ruff"
out=$(tu); rc=$?
[ $rc -eq 1 ] && ok || bad "pipx failure not propagated by tool-update.sh (exit $rc)"
base_set
out=$(DRY=1 tu pipx); rc=$?
{ [ $rc -eq 0 ] && has "$out" "WARN ruff behind" "tool-update.sh pipx did not plan"; } || bad "tool-update.sh pipx exited $rc"
PATH="$TMP/bin:/usr/bin:/bin" HOME="$TMP/home" TOOL_UPDATE_BIN_DIR="$TMP/emptybin" bash "$TOOLS" --any-installed && ok || bad "--any-installed ignores pipx venvs"
mkdir -p "$TMP/home2"
PATH="$TMP/nopipx:/usr/bin:/bin" HOME="$TMP/home2" TOOL_UPDATE_BIN_DIR="$TMP/emptybin" bash "$TOOLS" --any-installed && bad "--any-installed true with nothing installed" || ok
# the test table override never reaches pipx
base_set
out=$(TOOL_UPDATE_TABLE='
nothing|x/y|a|b|raw|a|nothing
' tu); rc=$?
has "$out" "not installed" "table override run"
hasnt "$(cat "$TMP/state/upgrades.log")" "ruff" "table override reached pipx"

echo "pipx-update: $pass passed, $fail failed"
[ "$fail" -eq 0 ]
