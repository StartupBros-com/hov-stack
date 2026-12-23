#!/usr/bin/env bash
# Black-box contract for harness-doctor check 10e3, the omp (Oh My Pi) rows (plan U5):
#   - no omp on PATH: no 10e3 header and no omp row
#   - omp below omp/OMP_VERSION's minimum: one warning naming scripts/omp-update.sh, nothing else
#   - links missing, or AGENTS.md a link to nothing: one warning naming ./setup; all in place: ok
#   - the settings omp reads: the private overlay.yml is handed over when present; omp stopping on
#     an overlay it cannot parse, or naming a models.yml it cannot load, is a warning with omp's
#     own line; a clean read lists the providers omp shows; a disabledProviders list without
#     antigravity-cli or agents (the private overlay's list replaces hov-omp.yml's) is a warning each
#   - the extension entry imports and the deny rules in effect are all checkable: ok; a deny rule
#     the guard cannot check in its form is a warning naming the tool omp then refuses
#   - no bun on PATH: a warning that the extension check cannot run
#   - omp refusing the only bun there (too old): one warning with omp's own reason and the newest
#     bun found, never "of unknown version"; a newer bun in BUN_INSTALL: every row runs on it and
#     names it, plus one warning that omp started outside hov-omp fails in that shell, which is
#     absent when omp still starts on the older bun
#   - hov-stack's own release binary (#1297), opt-in: an omp found only on PATH is an ok row saying
#     the machine updates it and which release hov-stack was tested on; with the binary installed
#     and the wrapper linked, the release check
#     and "omp on the shell/desktop PATH is hov-stack's wrapper" are ok; another omp ahead of the
#     wrapper on either PATH, or binary bytes that do not match the pin, are warnings
#
# Hermetic: omp, systemctl and hov-search are PATH stubs and every file is under one temp dir. bun is
# the real one when on PATH, else node standing in for it (doctor.ts is plain JavaScript; CI has
# node only).
set -uo pipefail

REPO=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)
DOCTOR=$REPO/scripts/harness-doctor.sh
TMP=$(mktemp -d /tmp/doctor-10e3.XXXXXX) || exit 1
trap 'rm -rf "$TMP"' EXIT

pass=0 fail=0
ok() { pass=$((pass + 1)); }
bad() { fail=$((fail + 1)); echo "FAIL: $*" >&2; }
contains() { case "$1" in *"$2"*) ok ;; *) bad "$3: missing '$2'"; printf '%s\n' "$1" >&2 ;; esac; }
eq() { if [ "$1" = "$2" ]; then ok; else bad "$3: got '$1'"; fi; }
omits() { case "$1" in *"$2"*) bad "$3: unexpectedly contained '$2'"; printf '%s\n' "$1" >&2 ;; *) ok ;; esac; }

# The doctor finds the overlay and omp's agent dir through these; GitHub's runners export
# XDG_CONFIG_HOME, which would point it away from the scratch HOME.
unset XDG_CONFIG_HOME XDG_DATA_HOME HOV_OMP_VERSION_FILE HOV_STACK_OVERLAY PI_CONFIG_FILES PI_CODING_AGENT_DIR BUN_INSTALL

H=$TMP/home
BASE=$TMP/base     # systemctl, hov-search
OMPBIN=$TMP/omp    # the omp stub
BUNBIN=$TMP/bun    # bun, or node as bun
mkdir -p "$BASE" "$OMPBIN" "$BUNBIN" "$H/.claude"
for n in systemctl hov-search; do printf '#!/usr/bin/env bash\nexit 0\n' >"$BASE/$n"; chmod +x "$BASE/$n"; done
# systemctl --user show-environment prints the desktop session's PATH when DESK_PATH names one.
printf '#!/usr/bin/env bash\n[ "$1 $2" = "--user show-environment" ] && [ -n "${DESK_PATH:-}" ] && echo "PATH=$DESK_PATH"\nexit 0\n' >"$BASE/systemctl"
if command -v bun >/dev/null 2>&1; then
  ln -s "$(command -v bun)" "$BUNBIN/bun"
else
  printf '#!/bin/sh\nexec %s "$@"\n' "$(command -v node)" >"$BUNBIN/bun"; chmod +x "$BUNBIN/bun"
fi
# The omp stub: --version from OMP_STUB_VERSION; `models` as OMP_STUB_MODELS says, recording the
# PI_CONFIG_FILES and ANTHROPIC_BASE_URL it was given; `config get disabledProviders` prints
# OMP_STUB_OFF (default: hov-omp.yml's own list).
cat >"$OMPBIN/omp" <<'EOF'
#!/bin/sh
# With OMP_STUB_BUN_GATE set, it refuses a bun older than 1.4.4 as omp's cli.ts does.
if [ -n "${OMP_STUB_BUN_GATE:-}" ]; then
  v=$(bun --version 2>/dev/null)
  case "$v" in
    1.4.[0-3] | 1.[0-3].* | 0.* | "") echo "error: Bun runtime must be >= 1.4.4 (found v$v). Please upgrade: bun upgrade" >&2; exit 1 ;;
  esac
fi
case "$1" in
  --version) echo "omp/${OMP_STUB_VERSION:-19.4.11}"; exit 0 ;;
  models)
    printf '%s\n' "${PI_CONFIG_FILES:-}" > "$OMP_STUB_REC/pi-config-files"
    printf '%s\n' "${ANTHROPIC_BASE_URL:-unset}" > "$OMP_STUB_REC/base-url"
    case "${OMP_STUB_MODELS:-ok}" in
      ok) printf 'google-ai-ultra (2)\n| x |\nhov-router (3)\n| y |\n'; exit 0 ;;
      badmodels) printf '  Failed to load config file models, Unexpected error: YAML Parse error: Unexpected token\nopenai (101)\n'; exit 0 ;;
      badoverlay) printf '1981 | minified source\n\nerror: Failed to parse config overlay /x/overlay.yml: SyntaxError: YAML Parse error\n      at UPt (cli.js:1986:21400)\n'; exit 1 ;;
    esac ;;
  config)
    [ "$2 $3" = "get disabledProviders" ] || exit 9
    printf '%s\n' "${OMP_STUB_OFF:-[\"antigravity-cli\",\"agents\"]}"; exit 0 ;;
esac
echo "omp stub: unexpected call: $*" >&2
exit 9
EOF
chmod +x "$OMPBIN/omp"
export OMP_STUB_REC=$TMP
JQ_DIR=$(dirname "$(command -v jq)")
NODE_DIR=$(dirname "$(command -v node)")
PY_DIR=$(dirname "$(command -v python3)")

# section <path> [env...]: the doctor's 10e3 rows (to the 10f header) with PATH=<path>.
section() {
  local path=$1
  shift
  env "$@" HOME="$H" PATH="$path" ANTHROPIC_BASE_URL=http://127.0.0.1:8788 \
    CLAUDE_MEMORY_LIVE_ROOT="$H/.claude/projects" \
    CLAUDE_MANAGED_SETTINGS_LOCK="$H/.claude/installed-managed-settings.json" \
    HARNESS_DOCTOR_SKIP_TESTS=1 \
    SYNC_EXAMINED=1 SYNC_STATUS=0 CODEX_OUTPUT="in sync" CODEX_STATUS=0 \
    COLLISION_OUTPUT="" COLLISION_STATUS=0 SWEEP_OUTPUT="" SWEEP_STATUS=0 \
    bash "$DOCTOR" 2>&1 | sed -n '/== 10e3\./,/== 10f\./p'
}
FULL=$OMPBIN:$BUNBIN:$BASE:$JQ_DIR:$NODE_DIR:$PY_DIR:/usr/bin:/bin
NO_BUN=$OMPBIN:$BASE:$JQ_DIR:$NODE_DIR:$PY_DIR:/usr/bin:/bin
NO_OMP=$BUNBIN:$BASE:$JQ_DIR:$NODE_DIR:$PY_DIR:/usr/bin:/bin
for d in /usr/bin /bin; do
  [ ! -x "$d/omp" ] && [ ! -x "$d/bun" ] || { echo "SKIP: $d holds omp or bun, so the PATH cases cannot be hermetic"; exit 0; }
done

out=$(env HOME="$H" PATH="$NO_OMP" HARNESS_DOCTOR_SKIP_TESTS=1 SYNC_EXAMINED=1 SYNC_STATUS=0 CODEX_OUTPUT="in sync" CODEX_STATUS=0 \
  COLLISION_OUTPUT="" COLLISION_STATUS=0 SWEEP_OUTPUT="" SWEEP_STATUS=0 \
  CLAUDE_MEMORY_LIVE_ROOT="$H/.claude/projects" CLAUDE_MANAGED_SETTINGS_LOCK="$H/.claude/installed-managed-settings.json" \
  bash "$DOCTOR" 2>&1)
omits "$out" "== 10e3." "no omp"
# The checkout's own path may hold "omp" (a worktree named omp-something).
if printf '%s\n' "$out" | sed "s|$REPO||g" | grep -Eq '^(WARN|  ok): .*(\bomp\b|hov-omp)'; then bad "no omp: an omp row was printed"; else ok; fi

out=$(section "$FULL" OMP_STUB_VERSION=18.13.1)
contains "$out" "WARN: omp 18.13.1 is older than" "old omp"
contains "$out" "scripts/omp-update.sh" "old omp"
omits "$out" "ok:" "old omp"

out=$(section "$FULL")
contains "$out" "ok: omp 19.4.11 (minimum" "links missing"
contains "$out" "not linked: ~/.omp/agent/AGENTS.md" "links missing"
contains "$out" "run ./setup" "links missing"
HOME=$H PATH=$FULL bash "$REPO/omp/link.sh" install >/dev/null 2>&1 || bad "omp/link.sh install failed in the temp HOME"
rm "$H/.omp/agent/AGENTS.md"
ln -s "$TMP/gone/AGENTS.md" "$H/.omp/agent/AGENTS.md"
out=$(section "$FULL")
eq "$(printf '%s\n' "$out" | grep -c '^WARN: ')" 1 "a broken AGENTS.md link: the number of warnings"
contains "$out" "not linked: ~/.omp/agent/AGENTS.md; run ./setup" "broken AGENTS.md link"
HOME=$H PATH=$FULL bash "$REPO/omp/link.sh" install >/dev/null 2>&1
out=$(section "$FULL")
contains "$out" "ok: omp 19.4.11: hov-stack's rules, agents and launcher linked" "links in place"
contains "$out" "ok: omp reads hov-omp.yml; models from google-ai-ultra (2), hov-router (3)" "settings, no overlay"
eq "$(cat "$TMP/pi-config-files")" "$REPO/omp/hov-omp.yml" "PI_CONFIG_FILES without an overlay"
eq "$(cat "$TMP/base-url")" unset "ANTHROPIC_BASE_URL as omp models saw it"
contains "$out" "ok: hov-stack's omp extension imports under bun (05-hov-mail 10-guards 20-hooks 30-mods-loop-breaker 31-mods-x-mcp-budget 40-memory 45-fleet 50-result-line 60-workflow 70-schedule)" "extension"
contains "$out" "Claude Code deny rules in effect are all in forms the omp guard checks" "deny rules"
omits "$out" "WARN:" "all in place"
contains "$out" "ok: omp comes from $OMPBIN/omp, which this machine updates, not hov-stack (hov-stack was tested on" "an omp on PATH, no hov-stack binary"
omits "$out" "hov-stack's wrapper" "an omp on PATH, no hov-stack binary: no PATH rows"

mkdir -p "$H/.config/hov-stack/omp"
printf 'models:\n  offline: true\n' >"$H/.config/hov-stack/omp/overlay.yml"
printf 'providers: {}\n' >"$H/.omp/agent/models.yml.tmp"
mv "$H/.omp/agent/models.yml.tmp" "$H/.omp/agent/models.yml"
out=$(section "$FULL")
contains "$out" "ok: omp reads hov-omp.yml, overlay.yml, models.yml;" "overlay"
eq "$(cat "$TMP/pi-config-files")" "$REPO/omp/hov-omp.yml:$H/.config/hov-stack/omp/overlay.yml" "PI_CONFIG_FILES with the overlay"
out=$(section "$FULL" OMP_STUB_OFF='["anthropic"]')
contains "$out" "WARN: omp's settings leave the antigravity-cli provider on: overlay.yml's disabledProviders replaces hov-omp.yml's list, so list antigravity-cli there too (omp says: [\"anthropic\"])" "overlay drops antigravity-cli"
contains "$out" "WARN: omp's settings leave the agents provider on" "overlay drops agents"
out=$(section "$FULL" OMP_STUB_OFF='["antigravity-cli","agents","anthropic"]')
omits "$out" "WARN:" "overlay repeats both"
out=$(section "$FULL" OMP_STUB_MODELS=badoverlay)
contains "$out" "WARN: omp cannot read its settings: error: Failed to parse config overlay /x/overlay.yml" "bad overlay"
omits "$out" "minified source" "bad overlay"
out=$(section "$FULL" OMP_STUB_MODELS=badmodels)
contains "$out" "WARN: omp cannot read its settings: Failed to load config file models" "bad models.yml"
omits "$out" "ok: omp reads" "bad models.yml"

printf '{"permissions":{"deny":["Bash(rm -rf:*)","Read(./.env)"]}}\n' >"$H/.claude/settings.json"
out=$(section "$FULL")
contains "$out" "WARN: omp refuses every Read call: Claude Code's deny rule Read(./.env) ($H/.claude/settings.json) is in a form the omp guard cannot check yet" "unchecked rule"
omits "$out" "Bash(rm -rf:*)" "a checked Bash rule"
omits "$out" "all in forms the omp guard checks" "unchecked rule"
out=$(section "$NO_BUN")
contains "$out" "WARN: bun is not on PATH, so the omp extension check cannot run" "no bun"

# A stale bun first on PATH (1.4.2) and a newer one in BUN_INSTALL (1.4.5, which hands every other
# call to the real bun, or node, so the extension check still runs).
OLDBUN=$TMP/oldbun
mkdir -p "$OLDBUN" "$TMP/newbun/bin"
printf '#!/bin/sh\n[ "$1" = --version ] && { echo 1.4.2; exit 0; }\nexec %s "$@"\n' "$BUNBIN/bun" >"$OLDBUN/bun"
printf '#!/bin/sh\n[ "$1" = --version ] && { echo 1.4.5; exit 0; }\nexec %s "$@"\n' "$BUNBIN/bun" >"$TMP/newbun/bin/bun"
chmod +x "$OLDBUN/bun" "$TMP/newbun/bin/bun"
STALE=$OMPBIN:$OLDBUN:$BASE:$JQ_DIR:$NODE_DIR:$PY_DIR:/usr/bin:/bin
rm -f "$H/.claude/settings.json"
out=$(section "$STALE" OMP_STUB_BUN_GATE=1)
contains "$out" "WARN: omp does not start (error: Bun runtime must be >= 1.4.4 (found v1.4.2)" "stale bun only"
contains "$out" "the newest bun found is 1.4.2 ($OLDBUN/bun)" "stale bun only"
omits "$out" "of unknown version" "stale bun only"
omits "$out" "ok:" "stale bun only"
out=$(section "$STALE" OMP_STUB_BUN_GATE=1 BUN_INSTALL="$TMP/newbun")
contains "$out" "ok: omp 19.4.11 (minimum" "a newer bun in BUN_INSTALL"
contains "$out" "on bun 1.4.5 ($TMP/newbun/bin/bun)" "a newer bun in BUN_INSTALL"
contains "$out" "WARN: omp started outside hov-omp fails in this shell: the bun first on PATH is 1.4.2 ($OLDBUN/bun) and omp says: error: Bun runtime must be >= 1.4.4" "a newer bun in BUN_INSTALL"
contains "$out" "ok: omp reads hov-omp.yml, overlay.yml, models.yml;" "a newer bun in BUN_INSTALL"
contains "$out" "ok: hov-stack's omp extension imports under bun" "a newer bun in BUN_INSTALL"
eq "$(printf '%s\n' "$out" | grep -c '^WARN: ')" 1 "a newer bun in BUN_INSTALL: the number of warnings"
out=$(section "$STALE" BUN_INSTALL="$TMP/newbun")
omits "$out" "omp started outside hov-omp" "an older bun omp still starts on"

# --- hov-stack's own release binary (#1297) ---------------------------------------------------
# The stub installed where scripts/omp-update.sh puts the pin, with an OMP_VERSION pinning its
# bytes for this platform, and the wrapper linked as ~/.local/bin/omp by omp/link.sh.
. "$REPO/omp/lib/binary.sh"
PLAT=$(omp_platform)
mkdir -p "$H/.local/share/hov-stack/omp/19.4.11"
cp "$OMPBIN/omp" "$H/.local/share/hov-stack/omp/19.4.11/omp"
SUM=$(sha256sum "$OMPBIN/omp" | awk '{ print $1 }')
printf 'pin 19.4.11\nmin 19.4.10\nsha256 %s %s\n' "$PLAT" "$SUM" >"$TMP/OMP_VERSION"
OWNED=$BUNBIN:$BASE:$JQ_DIR:$NODE_DIR:$PY_DIR:/usr/bin:/bin
HOME=$H PATH=$OWNED HOV_OMP_VERSION_FILE=$TMP/OMP_VERSION bash "$REPO/omp/link.sh" install >/dev/null 2>&1 \
  || bad "omp/link.sh install with hov-stack's binary failed"
[ "$(readlink "$H/.local/bin/omp")" = "$REPO/omp/bin/omp" ] || bad "omp/link.sh did not link ~/.local/bin/omp to the wrapper"
out=$(section "$H/.local/bin:$OWNED" HOV_OMP_VERSION_FILE="$TMP/OMP_VERSION" DESK_PATH="$OWNED:$H/.local/bin")
contains "$out" "ok: omp 19.4.11 is the pinned release ($H/.local/share/hov-stack/omp/19.4.11/omp)" "owned binary"
contains "$out" "ok: omp on the shell PATH is hov-stack's wrapper ($H/.local/bin/omp)" "owned binary, shell PATH"
contains "$out" "ok: omp on the desktop PATH is hov-stack's wrapper ($H/.local/bin/omp)" "owned binary, desktop PATH"
contains "$out" "ok: omp reads hov-omp.yml, overlay.yml, models.yml;" "owned binary: omp models runs on it"
omits "$out" "WARN:" "owned binary, wrapper first on both PATHs"
# Planted negatives: another omp ahead of the wrapper on either PATH; bytes that do not match.
out=$(section "$OMPBIN:$H/.local/bin:$OWNED" HOV_OMP_VERSION_FILE="$TMP/OMP_VERSION" DESK_PATH="$OMPBIN:$OWNED:$H/.local/bin")
contains "$out" "WARN: omp on the shell PATH is $OMPBIN/omp, not hov-stack's wrapper" "another omp first on the shell PATH"
contains "$out" "WARN: omp on the desktop PATH is $OMPBIN/omp, not hov-stack's wrapper" "another omp first on the desktop PATH"
contains "$out" "ok: omp 19.4.11 is the pinned release" "another omp on PATH: the binary still runs"
# No omp on a PATH at all: on the desktop nothing can start a bare omp (WSL's user manager), so ok;
# in the shell, omp typed by name does not start, a warning that says so rather than "take it off".
out=$(section "$H/.local/bin:$OWNED" HOV_OMP_VERSION_FILE="$TMP/OMP_VERSION" DESK_PATH="$OWNED")
contains "$out" "ok: no omp on the desktop PATH, so nothing started from the desktop runs omp without hov-omp" "no omp on the desktop PATH"
omits "$out" "WARN:" "no omp on the desktop PATH, wrapper first in the shell"
out=$(section "$OWNED" HOV_OMP_VERSION_FILE="$TMP/OMP_VERSION" DESK_PATH="$OWNED:$H/.local/bin")
contains "$out" "WARN: omp is not on the shell PATH, so omp typed by name does not start" "no omp on the shell PATH"
omits "$out" "missing, not hov-stack's wrapper" "no omp on the shell PATH: no take-it-off advice"
printf 'pin 19.4.11\nmin 19.4.10\nsha256 %s %s\n' "$PLAT" "$(printf '0%.0s' $(seq 64))" >"$TMP/OMP_VERSION.bad"
out=$(section "$H/.local/bin:$OWNED" HOV_OMP_VERSION_FILE="$TMP/OMP_VERSION.bad")
contains "$out" "WARN: omp 19.4.11 at $H/.local/share/hov-stack/omp/19.4.11/omp does not match its pinned sha256 or version" "tampered binary"

if [ "$fail" -ne 0 ]; then
  echo "FAILED — harness-doctor omp rows: $pass passed, $fail failed" >&2
  exit 1
fi
echo "PASS — harness-doctor omp rows: $pass checks"
