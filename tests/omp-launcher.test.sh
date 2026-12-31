#!/usr/bin/env bash
# tests/omp-launcher.test.sh: bin/hov-omp and omp/lib/plugin-dirs.py (plan KTD3, KTD4, U3), with a
# fake omp that records its arguments and environment.
#
#   - no omp: exits 1 naming scripts/omp-update.sh
#   - a plain run: the trusted extension first, every plugin folder, omp/plugin, then a fresh
#     --session-id; HOV_AS is omp-<first 8 of it>; PI_CONFIG_FILES is omp/hov-omp.yml alone;
#     ANTHROPIC_BASE_URL is unset; the router key reaches omp in HOV_ROUTER_KEY only, never in
#     its arguments or in anything hov-omp prints
#   - plugin folders: user-scope installs, a project-scope install only under its project, the
#     CLAUDE_CODE_PLUGIN_DIRS list minus mods, skill-plugins; a folder with no manifest, a
#     disabled plugin and a built-in are left out; the hov plugin's hooks are not run by the shim
#   - the private overlay: overlay.yml second and an existing PI_CONFIG_FILES third; its env file
#     exported; its extensions and plugin-dirs lists appended, comments and blanks skipped;
#     HOV_STACK_OVERLAY moves it and a relative XDG_CONFIG_HOME is ignored
#   - --as and --as= name the session and are not passed on; a resume, continue or session flag
#     gets no new --session-id; everything after -- passes through untouched
#   - a subcommand gets the environment and no flags
#   - Claude Code's CLAUDE_ENV_FILE does not reach omp, for a subcommand too
#   - no router key with a models.yml that names HOV_ROUTER_KEY stops before omp starts; with no
#     such models.yml omp starts without one; a key already in the environment is kept
#   - the bun omp runs on: the newest of PATH's first, mise's, and $BUN_INSTALL's (else ~/.bun's)
#     goes first on PATH, for a subcommand too; PATH is untouched when that one is already first
#     (on a relative PATH entry too), when no bun answers with a version, and when there is no
#     bun at all; a bun in a folder with a colon is passed over; a bun that never answers is
#     given 5 s; mise is asked with auto-install off
#   - hov-guard's rm stand-in: with HOV_GUARD_RM=on, from the environment or the overlay's env
#     file, its folder goes first on PATH, ahead of a bun folder the launcher moved up, for a
#     subcommand too; a later copy of the folder is dropped; PATH is untouched when the switch is
#     unset or off, when the folder holds no rm, and when its name is relative or holds a colon
#   - omp/plugin/.mcp.json passes omp no ${VAR} argument, which omp would not expand
#   - omp/hov-omp.yml keeps antigravity-cli disabled
set -euo pipefail
ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)
WORK=$(mktemp -d) || exit 1
trap 'rm -rf "$WORK"' EXIT
fail() { echo "FAIL: $*" >&2; exit 1; }
pass=0
ok() { pass=$((pass + 1)); echo "ok $pass - $*"; }

KEY=sk-test-ROUTERKEY-0123456789
REC=$WORK/rec
mkdir -p "$WORK/bin" "$REC"
command -v python3 >/dev/null || fail "python3 is needed"
ln -s "$(command -v python3)" "$WORK/bin/python3"
cat > "$WORK/bin/omp" <<'EOF'
#!/bin/sh
# The fake omp: arguments one a line, then the environment; prints nothing.
: > "$OMP_REC/argv"
for a in "$@"; do printf '%s\n' "$a" >> "$OMP_REC/argv"; done
env > "$OMP_REC/env"
EOF
chmod +x "$WORK/bin/omp"
export PATH=$WORK/bin:/usr/bin:/bin OMP_REC=$REC
unset CLAUDE_CONFIG_DIR XDG_CONFIG_HOME XDG_DATA_HOME HOV_OMP_VERSION_FILE HOV_STACK_OVERLAY PI_CONFIG_FILES PI_CODING_AGENT_DIR \
  HOV_ROUTER_KEY HOV_AS HOV_SESSION_ID HOV_OMP_BIN CLAUDE_CODE_PLUGIN_DIRS BUN_INSTALL \
  HOV_GUARD_RM HOV_GUARD_RM_DIR PI_DISABLE_RM_BUILTIN

H=$WORK/home
P=$WORK/plug
mkdir -p "$H/.claude/plugins" "$H/.claude/mods/amod/.claude-plugin" "$H/.claude/skills/skp/.claude-plugin" "$WORK/proj/sub" "$WORK/nomanifest"
for name in guarded hov off proj envplug; do
  mkdir -p "$P/$name/.claude-plugin"
  printf '{"name":"%s"}\n' "$name" > "$P/$name/.claude-plugin/plugin.json"
done
printf '{"name":"amod"}\n' > "$H/.claude/mods/amod/.claude-plugin/plugin.json"
printf '{"name":"skp"}\n' > "$H/.claude/skills/skp/.claude-plugin/plugin.json"
python3 - "$H" "$P" "$WORK" "$KEY" <<'PY'
import json, sys
home, plug, work, key = sys.argv[1:]
settings = {
    "env": {
        "ANTHROPIC_CUSTOM_HEADERS": f"x-other: 1\nx-api-key: {key}",
        "CLAUDE_CODE_PLUGIN_DIRS": f"{plug}/envplug:{home}/.claude/mods/amod:{work}/nomanifest",
    },
    "enabledPlugins": {"guarded@mk": True, "hov@mk": True, "off@mk": False, "builtin@mk": True, "proj@mk": True},
}
installed = {"plugins": {
    "guarded@mk": [{"scope": "user", "installPath": f"{plug}/guarded"}],
    "hov@mk": [{"scope": "user", "installPath": f"{plug}/hov"}],
    "off@mk": [{"scope": "user", "installPath": f"{plug}/off"}],
    "builtin@mk": [{"scope": "user"}],
    "proj@mk": [{"scope": "project", "projectPath": f"{work}/proj", "installPath": f"{plug}/proj"}],
}}
json.dump(settings, open(f"{home}/.claude/settings.json", "w"))
json.dump(installed, open(f"{home}/.claude/plugins/installed_plugins.json", "w"))
PY

# launch <cwd> [args...]: run hov-omp under HOME=$H from <cwd>; sets rc and out (what it printed).
launch() {
  local dir=$1
  shift
  rm -f "$REC/argv" "$REC/env"
  rc=0
  out=$(cd "$dir" && HOME=$H bash "$ROOT/bin/hov-omp" "$@" 2>&1) || rc=$?
}
argv() { cat "$REC/argv"; }
envv() { sed -n "s/^$1=//p" "$REC/env"; }
has_env() { grep -q "^$1=" "$REC/env"; }
# arg_after <flag>: every value that follows <flag> in the recorded arguments, one a line.
arg_after() { awk -v f="$1" 'prev == f { print } { prev = $0 }' "$REC/argv"; }

rc=0
out=$(HOME=$H HOV_OMP_BIN=$WORK/none/omp bash "$ROOT/bin/hov-omp" 2>&1) || rc=$?
[ "$rc" = 1 ] && [[ $out == *"scripts/omp-update.sh"* ]] || fail "no omp: exit $rc, printed: $out"
ok "no omp: exits 1 naming scripts/omp-update.sh"

ANTHROPIC_BASE_URL=http://127.0.0.1:8788 launch "$WORK" -p "hello world" --model hov-router/x
[ "$rc" = 0 ] || fail "plain run exited $rc: $out"
[ -z "$out" ] || fail "hov-omp printed something on a plain run: $out"
[ "$(sed -n 1,2p "$REC/argv" | paste -sd' ')" = "--trusted-extension $ROOT/omp/extension/index.ts" ] \
  || fail "the trusted extension is not first: $(argv | head -3)"
sid=$(arg_after --session-id)
[[ $sid =~ ^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$ ]] || fail "no fresh --session-id: $(argv)"
[ "$(tail -n 4 "$REC/argv" | paste -sd'|')" = "-p|hello world|--model|hov-router/x" ] || fail "the user's arguments are not last and in order: $(argv)"
[ "$(envv HOV_SESSION_ID)" = "$sid" ] && [ "$(envv HOV_AS)" = "omp-${sid:0:8}" ] || fail "HOV_AS/HOV_SESSION_ID: $(envv HOV_AS) $(envv HOV_SESSION_ID) for $sid"
[ "$(envv PI_CONFIG_FILES)" = "$ROOT/omp/hov-omp.yml" ] || fail "PI_CONFIG_FILES with no overlay: $(envv PI_CONFIG_FILES)"
[ "$(envv HOV_OMP_STACK)" = "$ROOT" ] || fail "HOV_OMP_STACK: $(envv HOV_OMP_STACK)"
! has_env ANTHROPIC_BASE_URL || fail "ANTHROPIC_BASE_URL reached omp"
[ "$(envv HOV_ROUTER_KEY)" = "$KEY" ] || fail "the router key did not reach omp in HOV_ROUTER_KEY"
! grep -qF "$KEY" "$REC/argv" || fail "the router key is in omp's arguments"
ok "plain run: extension first, fresh session id, HOV_AS from it, key in the environment only, no ANTHROPIC_BASE_URL"

dirs=$(arg_after --plugin-dir | paste -sd' ')
[ "$dirs" = "$P/guarded $P/hov $P/envplug $H/.claude/skills/skp $ROOT/omp/plugin" ] || fail "plugin folders outside the project: $dirs"
[ "$(envv HOV_OMP_HOOK_DIRS)" = "$P/guarded:$P/envplug:$H/.claude/skills/skp" ] || fail "HOV_OMP_HOOK_DIRS: $(envv HOV_OMP_HOOK_DIRS)"
launch "$WORK/proj/sub"
dirs=$(arg_after --plugin-dir | paste -sd' ')
[ "$dirs" = "$P/guarded $P/hov $P/proj $P/envplug $H/.claude/skills/skp $ROOT/omp/plugin" ] || fail "plugin folders inside the project: $dirs"
# hov-guard's own omp extension is loaded, and its hooks.json is not run beside it.
cp "$H/.claude/settings.json" "$WORK/settings.keep"
cp "$H/.claude/plugins/installed_plugins.json" "$WORK/installed.keep"
GUARD=$H/guard-plugin
mkdir -p "$GUARD/.claude-plugin" "$GUARD/hooks"
printf '{"name": "hov-guard", "version": "1.0.0"}\n' >"$GUARD/.claude-plugin/plugin.json"
printf '{"hooks": {}}\n' >"$GUARD/hooks/hooks.json"
printf 'export default () => {}\n' >"$GUARD/hooks/omp.js"
python3 - "$H" "$GUARD" <<'PY'
import json, sys
home, guard = sys.argv[1:]
for path, change in (
    ("settings.json", lambda data: data["enabledPlugins"].update({"hov-guard@hov": True})),
    ("plugins/installed_plugins.json", lambda data: data["plugins"].update({"hov-guard@hov": [{"scope": "user", "installPath": guard}]})),
):
    data = json.load(open(f"{home}/.claude/{path}"))
    change(data)
    json.dump(data, open(f"{home}/.claude/{path}", "w"))
PY
launch "$WORK"
[ "$(arg_after --trusted-extension | paste -sd' ')" = "$ROOT/omp/extension/index.ts $GUARD/hooks/omp.js" ] || fail "hov-guard's omp extension is not loaded: $(arg_after --trusted-extension)"
[[ :$(envv HOV_OMP_HOOK_DIRS): != *:$GUARD:* ]] || fail "hov-guard's hooks.json is run beside its extension"
mv "$WORK/settings.keep" "$H/.claude/settings.json"
mv "$WORK/installed.keep" "$H/.claude/plugins/installed_plugins.json"
ok "hov-guard comes as its own omp extension, not through the hook shim"
ok "plugin folders: user and project installs, the env list minus mods and no-manifest folders, skill-plugins; hov's hooks left to hov-mail"

O=$H/.config/hov-stack
mkdir -p "$O/omp" "$P/extra/.claude-plugin"
printf 'enabledModels: []\n' > "$O/omp/overlay.yml"
# Shell syntax, sourced with set -a as claude-env.sh sources it.
printf "OVERLAY_SAYS='hi there'\n" > "$O/env"
printf '# mine\n\n/x/ext.ts\n' > "$O/omp/extensions"
printf '%s\n' "# extra" "$P/extra" > "$O/omp/plugin-dirs"
PI_CONFIG_FILES=/x/extra.yml launch "$WORK"
[ "$rc" = 0 ] || fail "overlay run exited $rc: $out"
[ "$(envv PI_CONFIG_FILES)" = "$ROOT/omp/hov-omp.yml:$O/omp/overlay.yml:/x/extra.yml" ] || fail "PI_CONFIG_FILES order: $(envv PI_CONFIG_FILES)"
[ "$(envv OVERLAY_SAYS)" = "hi there" ] || fail "the overlay env file was not exported"
[ "$(arg_after --trusted-extension | paste -sd' ')" = "$ROOT/omp/extension/index.ts /x/ext.ts" ] || fail "extensions: $(arg_after --trusted-extension)"
[ "$(arg_after --plugin-dir | tail -n 2 | paste -sd' ')" = "$ROOT/omp/plugin $P/extra" ] || fail "overlay plugin-dirs not last: $(arg_after --plugin-dir)"
[[ $(envv HOV_OMP_HOOK_DIRS) == *":$P/extra" ]] || fail "an overlay plugin folder's hooks are not run: $(envv HOV_OMP_HOOK_DIRS)"
mkdir -p "$WORK/ov2/omp"
printf 'x: 1\n' > "$WORK/ov2/omp/overlay.yml"
HOV_STACK_OVERLAY=$WORK/ov2 launch "$WORK"
[ "$(envv PI_CONFIG_FILES)" = "$ROOT/omp/hov-omp.yml:$WORK/ov2/omp/overlay.yml" ] || fail "HOV_STACK_OVERLAY: $(envv PI_CONFIG_FILES)"
XDG_CONFIG_HOME=relative launch "$WORK"
[ "$(envv PI_CONFIG_FILES)" = "$ROOT/omp/hov-omp.yml:$O/omp/overlay.yml" ] || fail "a relative XDG_CONFIG_HOME was used: $(envv PI_CONFIG_FILES)"
rm -rf "${O:?}/omp/extensions" "${O:?}/omp/plugin-dirs" "${O:?}/env"
ok "overlay: overlay.yml second, PI_CONFIG_FILES third, env exported, extensions and plugin-dirs appended; HOV_STACK_OVERLAY and XDG rules"

launch "$WORK" --as alpha -p hi
{ [ "$(envv HOV_AS)" = alpha ] && ! grep -qx -- '--as' "$REC/argv" && ! grep -qx alpha "$REC/argv"; } || fail "--as: HOV_AS=$(envv HOV_AS), argv: $(argv)"
launch "$WORK" --as=beta
{ [ "$(envv HOV_AS)" = beta ] && ! grep -q -- '--as' "$REC/argv"; } || fail "--as=: HOV_AS=$(envv HOV_AS)"
launch "$WORK" --as
[ "$rc" = 1 ] && [[ $out == *"--as needs a name"* ]] && [ ! -f "$REC/argv" ] || fail "--as with no name: exit $rc, $out"
for flag in "--resume abc" "-c" "--session=s1" "--no-session" "--fork abc"; do
  # shellcheck disable=SC2086 # the flag and its value are two words on purpose
  launch "$WORK" $flag
  [ -z "$(arg_after --session-id)" ] || fail "$flag got a new --session-id"
  ! has_env HOV_SESSION_ID || fail "$flag set HOV_SESSION_ID"
  [[ $(envv HOV_AS) =~ ^omp-[0-9a-f]{8}$ ]] || fail "$flag: HOV_AS=$(envv HOV_AS)"
  [ "$(envv HOV_AS_GENERATED)" = 1 ] || fail "$flag did not mark HOV_AS_GENERATED=1"
done
launch "$WORK" --session-id 12345678-1111-4222-8333-444444444444 -p hi
[ "$(envv HOV_SESSION_ID)" = 12345678-1111-4222-8333-444444444444 ] || fail "--session-id did not export HOV_SESSION_ID"
[ "$(envv HOV_AS)" = omp-12345678 ] || fail "--session-id HOV_AS=$(envv HOV_AS)"
[ "$(envv HOV_AS_GENERATED)" = 1 ] || fail "--session-id did not mark HOV_AS_GENERATED=1"
launch "$WORK" --as explicit-box --session-id 12345678-1111-4222-8333-444444444444 -p hi
[ "$(envv HOV_AS)" = explicit-box ] && ! has_env HOV_AS_GENERATED || fail "--as with --session-id: HOV_AS=$(envv HOV_AS)"
launch "$WORK" -- --as x
[ "$(tail -n 3 "$REC/argv" | paste -sd' ')" = "-- --as x" ] && [[ $(envv HOV_AS) == omp-* ]] || fail "after --: $(argv)"
ok "--as names the session and stays out of omp's arguments; resume flags get no new id; --session-id exports its own id; -- passes the rest through"

launch "$WORK" models
[ "$(argv)" = models ] || fail "hov-omp models passed: $(argv)"
[ "$(envv PI_CONFIG_FILES)" = "$ROOT/omp/hov-omp.yml:$O/omp/overlay.yml" ] && [ "$(envv HOV_ROUTER_KEY)" = "$KEY" ] || fail "a subcommand did not get the environment"
launch "$WORK" skill list
[ "$(argv | paste -sd' ')" = "skill list" ] || fail "hov-omp skill list passed: $(argv)"
launch "$WORK" "fix the bug"
grep -qx -- --trusted-extension "$REC/argv" && [ "$(tail -n 1 "$REC/argv")" = "fix the bug" ] || fail "a prompt was taken for a subcommand: $(argv)"
ok "a subcommand gets the environment and no flags; a prompt is not a subcommand"

for sub in "" models; do
  # shellcheck disable=SC2086 # no word for a plain run
  CLAUDE_ENV_FILE=$H/.claude/claude-env.sh launch "$WORK" $sub
  ! grep -q '^CLAUDE_ENV_FILE=' "$REC/env" || fail "omp was handed Claude Code's env file (${sub:-plain run})"
done
ok "Claude Code's env file is not passed to omp, for a subcommand too"

python3 - "$H/.claude/settings.json" <<'PY'
import json, sys
p = sys.argv[1]
s = json.load(open(p))
s["env"]["ANTHROPIC_CUSTOM_HEADERS"] = "x-other: 1"
json.dump(s, open(p, "w"))
PY
launch "$WORK"
{ [ "$rc" = 0 ] && ! has_env HOV_ROUTER_KEY; } || fail "no key and no models.yml: exit $rc, key set: $(has_env HOV_ROUTER_KEY && echo yes)"
mkdir -p "$H/.omp/agent"
printf 'providers:\n  hov-router:\n    apiKey: HOV_ROUTER_KEY\n' > "$H/.omp/agent/models.yml"
launch "$WORK"
[ "$rc" = 1 ] && [[ $out == *"hov-router-key-install"* ]] && [ ! -f "$REC/argv" ] || fail "no key with a models.yml naming it: exit $rc, $out"
HOV_ROUTER_KEY=from-env launch "$WORK"
[ "$rc" = 0 ] && [ "$(envv HOV_ROUTER_KEY)" = from-env ] || fail "a key in the environment was not kept"
ok "no key: omp starts unless models.yml names HOV_ROUTER_KEY, which stops it; a key in the environment is kept"

# stub_bun <file> <what --version prints>
stub_bun() {
  mkdir -p "${1%/*}"
  printf '#!/bin/sh\n[ "$1" = --version ] && { echo "%s"; exit 0; }\nexit 9\n' "$2" > "$1"
  chmod +x "$1"
}
for d in /usr/bin /bin; do
  [ ! -x "$d/bun" ] && [ ! -x "$d/mise" ] || fail "$d holds bun or mise, so the bun cases cannot be hermetic"
done
TEST_PATH=$PATH
rm -f "$H/.omp/agent/models.yml"
launch "$WORK"
[ "$(envv PATH)" = "$TEST_PATH" ] || fail "no bun anywhere, yet PATH changed: $(envv PATH)"
stub_bun "$WORK/oldbun/bun" 1.4.2
stub_bun "$H/.bun/bin/bun" 1.4.5
PATH=$WORK/oldbun:$TEST_PATH launch "$WORK"
[ "$(envv PATH)" = "$H/.bun/bin:$WORK/oldbun:$TEST_PATH" ] || fail "a newer ~/.bun/bin/bun did not go first: $(envv PATH)"
PATH=$WORK/oldbun:$TEST_PATH launch "$WORK" models
[ "$(argv)" = models ] && [ "$(envv PATH)" = "$H/.bun/bin:$WORK/oldbun:$TEST_PATH" ] || fail "a subcommand did not get the newer bun: $(envv PATH)"
stub_bun "$WORK/alt/bin/bun" 1.4.3
PATH=$WORK/oldbun:$TEST_PATH BUN_INSTALL=$WORK/alt launch "$WORK"
[ "$(envv PATH)" = "$WORK/alt/bin:$WORK/oldbun:$TEST_PATH" ] || fail "BUN_INSTALL's bun was not used in place of ~/.bun: $(envv PATH)"
stub_bun "$WORK/misebun/bin/bun" 1.4.6
mkdir -p "$WORK/misebin"
printf '#!/bin/sh\necho "$MISE_AUTO_INSTALL" > "%s"\n[ "$*" = "which bun" ] && { echo "%s"; exit 0; }\nexit 1\n' "$WORK/mise-auto" "$WORK/misebun/bin/bun" > "$WORK/misebin/mise"
chmod +x "$WORK/misebin/mise"
PATH=$WORK/oldbun:$WORK/misebin:$TEST_PATH launch "$WORK"
[ "$(envv PATH)" = "$WORK/misebun/bin:$WORK/oldbun:$WORK/misebin:$TEST_PATH" ] || fail "mise's newer bun did not go first: $(envv PATH)"
stub_bun "$WORK/topbun/bun" 1.5.0
PATH=$WORK/topbun:$WORK/misebin:$TEST_PATH launch "$WORK"
[ "$(envv PATH)" = "$WORK/topbun:$WORK/misebin:$TEST_PATH" ] || fail "the newest bun was already first, yet PATH changed: $(envv PATH)"
stub_bun "$WORK/badbun/bun" "mise ERROR Config files in /x are not trusted."
PATH=$WORK/badbun:$TEST_PATH launch "$WORK"
[ "$(envv PATH)" = "$H/.bun/bin:$WORK/badbun:$TEST_PATH" ] || fail "a bun printing no version was kept first: $(envv PATH)"
[ "$(cat "$WORK/mise-auto")" = 0 ] || fail "mise was asked for its bun with auto-install on: $(cat "$WORK/mise-auto")"
mkdir -p "$WORK/hangbun"
printf '#!/bin/sh\nsleep 30\necho 9.9.9\n' > "$WORK/hangbun/bun"
chmod +x "$WORK/hangbun/bun"
t0=$SECONDS
PATH=$WORK/hangbun:$TEST_PATH launch "$WORK"
[ $((SECONDS - t0)) -lt 15 ] && [ "$(envv PATH)" = "$H/.bun/bin:$WORK/hangbun:$TEST_PATH" ] \
  || fail "a bun that never answers held the launch $((SECONDS - t0)) s or kept its place: $(envv PATH)"
PATH=topbun:$TEST_PATH launch "$WORK"
[ "$(envv PATH)" = "topbun:$TEST_PATH" ] || fail "a newer bun on a relative PATH entry was passed over for an older one: $(envv PATH)"
stub_bun "$WORK/co:lon/bin/bun" 1.9.0
PATH=$WORK/oldbun:$TEST_PATH BUN_INSTALL=$WORK/co:lon launch "$WORK"
[ "$(envv PATH)" = "$WORK/oldbun:$TEST_PATH" ] || fail "a bun in a folder with a colon went on PATH: $(envv PATH)"
rm -rf "$H/.bun"
ok "omp gets the newest bun first on PATH (PATH's, mise's, BUN_INSTALL's or ~/.bun's), subcommands too; PATH is left alone when that one is already first or none answers; a bun that never answers holds the launch at most 5 s; mise installs nothing"

# The rm stand-in. A stub stands in for it: the launcher only asks whether the folder holds an rm
# it can run, and nothing here calls it.
G=$WORK/guard
mkdir -p "$G" "$WORK/norm" "$WORK/gu:ard" "$H/.local/lib/hov-guard/bin"
printf '#!/bin/sh\nexit 0\n' > "$G/rm"
chmod +x "$G/rm"
cp "$G/rm" "$WORK/gu:ard/rm"
HOV_GUARD_RM_DIR=$G launch "$WORK"
[ "$(envv PATH)" = "$TEST_PATH" ] || fail "the stand-in went on PATH with the switch unset: $(envv PATH)"
HOV_GUARD_RM=off HOV_GUARD_RM_DIR=$G launch "$WORK"
[ "$(envv PATH)" = "$TEST_PATH" ] || fail "the stand-in went on PATH with the switch off: $(envv PATH)"
[ -z "$(envv PI_DISABLE_RM_BUILTIN)" ] || fail "omp's own rm was turned off with no stand-in to take its place"
HOV_GUARD_RM=on HOV_GUARD_RM_DIR=$G launch "$WORK"
[ "$(envv PATH)" = "$G:$TEST_PATH" ] || fail "the stand-in folder is not first on PATH: $(envv PATH)"
[ "$(envv PI_DISABLE_RM_BUILTIN)" = 1 ] || fail "omp's own rm, which its shell finds before PATH, was left on ahead of the stand-in"
HOV_GUARD_RM=on HOV_GUARD_RM_DIR=$G/ launch "$WORK" models
[ "$(argv)" = models ] && [ "$(envv PATH)" = "$G:$TEST_PATH" ] || fail "a subcommand did not get the stand-in: $(envv PATH)"
stub_bun "$WORK/oldbun/bun" 1.4.2
stub_bun "$H/.bun/bin/bun" 1.4.5
PATH=$WORK/oldbun:$TEST_PATH HOV_GUARD_RM=on HOV_GUARD_RM_DIR=$G launch "$WORK"
[ "$(envv PATH)" = "$G:$H/.bun/bin:$WORK/oldbun:$TEST_PATH" ] || fail "the stand-in is not ahead of the bun folder the launcher moved up: $(envv PATH)"
rm -rf "$H/.bun"
PATH=$WORK/bin:$G:/usr/bin:$G:/bin HOV_GUARD_RM=on HOV_GUARD_RM_DIR=$G launch "$WORK"
[ "$(envv PATH)" = "$G:$WORK/bin:/usr/bin:/bin" ] || fail "a later copy of the stand-in folder was kept, or the folder is not first: $(envv PATH)"
PATH=$WORK/bin:$G:$G:$G:/usr/bin:/bin HOV_GUARD_RM=on HOV_GUARD_RM_DIR=$G launch "$WORK"
[ "$(envv PATH)" = "$G:$WORK/bin:/usr/bin:/bin" ] || fail "later copies of the stand-in folder next to each other were kept: $(envv PATH)"
PATH=$G:$TEST_PATH HOV_GUARD_RM=on HOV_GUARD_RM_DIR=$G launch "$WORK"
[ "$(envv PATH)" = "$G:$TEST_PATH" ] || fail "the stand-in was already first, yet PATH changed: $(envv PATH)"
[ "$(envv PI_DISABLE_RM_BUILTIN)" = 1 ] || fail "omp's own rm was left on when the stand-in was first already"
HOV_GUARD_RM=on launch "$WORK"
[ "$(envv PATH)" = "$TEST_PATH" ] || fail "a default folder with no rm went on PATH: $(envv PATH)"
cp "$G/rm" "$H/.local/lib/hov-guard/bin/rm"
HOV_GUARD_RM=on launch "$WORK"
[ "$(envv PATH)" = "$H/.local/lib/hov-guard/bin:$TEST_PATH" ] || fail "the default stand-in folder is not first on PATH: $(envv PATH)"
printf 'HOV_GUARD_RM=on\n' > "$O/env"
launch "$WORK"
[ "$(envv PATH)" = "$H/.local/lib/hov-guard/bin:$TEST_PATH" ] && [ "$(envv HOV_GUARD_RM)" = on ] \
  || fail "the overlay's env file did not switch the stand-in on: $(envv PATH)"
printf 'HOV_GUARD_RM=on\nHOV_GUARD_RM_DIR=%s\n' "$G" > "$O/env"
launch "$WORK" models
[ "$(argv)" = models ] && [ "$(envv PATH)" = "$G:$TEST_PATH" ] || fail "the overlay's env file did not name the stand-in folder for a subcommand: $(envv PATH)"
rm -f "$O/env" "$H/.local/lib/hov-guard/bin/rm"
HOV_GUARD_RM=on HOV_GUARD_RM_DIR=$WORK/norm launch "$WORK"
[ "$(envv PATH)" = "$TEST_PATH" ] || fail "a folder with no rm went on PATH: $(envv PATH)"
HOV_GUARD_RM=on HOV_GUARD_RM_DIR=guard launch "$WORK"
[ "$(envv PATH)" = "$TEST_PATH" ] || fail "a relative stand-in folder went on PATH: $(envv PATH)"
HOV_GUARD_RM=on HOV_GUARD_RM_DIR=$WORK/gu:ard launch "$WORK"
[ "$(envv PATH)" = "$TEST_PATH" ] || fail "a stand-in folder with a colon went on PATH: $(envv PATH)"
ok "hov-guard's rm stand-in goes first on PATH with HOV_GUARD_RM=on (environment or overlay env file), ahead of a moved bun, subcommands too; a later copy is dropped; unset, off, no rm, a relative folder and a folder with a colon leave PATH alone; omp's builtin rm is off only while the stand-in is on PATH"

python3 - "$ROOT/omp/plugin/.mcp.json" <<'PY' || fail "omp/plugin/.mcp.json passes omp an argument it would not expand"
import json, sys
servers = json.load(open(sys.argv[1]))["mcpServers"]
bad = [a for s in servers.values() for a in s.get("args", []) if "${" in a and "${CLAUDE_PLUGIN_ROOT}" not in a]
sys.exit(1 if bad or "--as" in servers["hov"].get("args", []) else 0)
PY
awk '/^disabledProviders:/ { on = 1; next } on && /^[^ #-]/ { on = 0 } on && /- antigravity-cli$/ { found = 1 } END { exit !found }' "$ROOT/omp/hov-omp.yml" \
  || fail "omp/hov-omp.yml no longer disables antigravity-cli"
ok "omp/plugin/.mcp.json has no \${VAR} argument; omp/hov-omp.yml disables antigravity-cli"

echo "PASS: omp launcher ($pass checks)"
