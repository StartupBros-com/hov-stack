#!/usr/bin/env bash
# ./setup and hov-guard in Codex, with a stand-in codex: it is installed from the marketplace on
# the branch codex, and the row says ok only when Codex itself says that it trusts the hooks.
set -euo pipefail
REPO=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)
WORK=$(mktemp -d /tmp/setup-guards.XXXXXX) || exit 1
trap 'rm -rf "${WORK:?}"' EXIT
fail() { echo "FAIL: $*" >&2; exit 1; }

mkdir -p "$WORK/bin" "$WORK/node" "$WORK/user"
ln -s "$(readlink -f "$(command -v node)")" "$WORK/node/node"
cat >"$WORK/bin/codex" <<'JS'
#!/usr/bin/env node
// state.json: plugins (id -> enabled), trust, hooks (false: turned off), refuse (offline), mode
const fs = require('fs');
const file = `${process.env.HOME}/state.json`;
const state = JSON.parse(fs.readFileSync(file, 'utf8'));
const args = process.argv.slice(2).join(' ');
const save = () => fs.writeFileSync(file, JSON.stringify(state));
if (args === 'plugin list --json') {
  if (state.mode === 'old') { console.error("error: unrecognized subcommand 'plugin'"); process.exit(2); }
  console.log(JSON.stringify({ installed: Object.entries(state.plugins).map(([pluginId, enabled]) => ({ pluginId, version: '0.1.17', installed: true, enabled })) }));
} else if (args === 'app-server') {
  if (state.mode === 'dies' || process.env.GIT_ALLOW_PROTOCOL !== 'none') process.exit(1);
  require('readline').createInterface({ input: process.stdin }).on('line', (line) => {
    const { id, method } = JSON.parse(line);
    if (method === 'initialize') console.log(`not json\n${JSON.stringify({ id, result: {} })}`);
    if (method !== 'hooks/list') return;
    if (state.mode === 'nolist') { console.log(JSON.stringify({ id, error: { code: -32600 } })); return; }
    const hook = (pluginId, eventName, trustStatus) => ({ pluginId, eventName, trustStatus, enabled: state.hooks !== 'one off' });
    const hooks = state.hooks === false ? [] : [
      hook('hov-guard@hov-codex', 'preToolUse', state.trust), hook('hov-guard@hov-codex', 'preToolUse', 'trusted'),
      hook('hov-guard@hov-codex', 'postToolUse', 'trusted'), hook('other@else', 'preToolUse', 'trusted'), hook(null, 'preToolUse', 'trusted')];
    console.log(JSON.stringify({ id, result: { data: [{ cwd: '/', hooks }] } }));
  });
} else {
  fs.appendFileSync(`${process.env.HOME}/calls`, `${args}\n`);
  if (state.refuse) { console.error('Error: refused'); process.exit(1); }
  if (args === 'plugin add hov-guard@hov-codex') { state.plugins['hov-guard@hov-codex'] = true; save(); }
}
JS
chmod +x "$WORK/bin/codex"

state() { printf '%s\n' "$1" >"$WORK/user/state.json"; }
calls() { cat "$WORK/user/calls" 2>/dev/null || :; }
out=''
run() {  # run <with codex: 1 or 0> [setup args]: sets out; a setup that stops halfway fails
  local path="$WORK/node:/usr/bin:/bin" rc=0
  [ "$1" = 0 ] || path="$WORK/bin:$path"
  shift
  out=$(HOME="$WORK/user" CLAUDE_CONFIG_DIR='' CODEX_HOME='' XDG_DATA_HOME='' XDG_STATE_HOME='' XDG_CONFIG_HOME='' HOV_STACK_OVERLAY='' HOV_GUARD_COMMANDS='' \
    PATH=$path bash "$REPO/setup" --no-dcg "$@" 2>&1) || rc=$?
  case "$*:$out" in
    --check:*'hov-stack --check:'* | :*'left alone on purpose:'*) ;;
    *) printf '%s\n' "$out" >&2; fail "setup $* stopped halfway (exit $rc)" ;;
  esac
}
row() {  # row <what it shows> <state> <words>
  case "$out" in *"  codex-guard  $2"*"$3"*) ;; *) printf '%s\n' "$out" >&2; fail "$1: no codex-guard row '$2 ... $3'" ;; esac
}
both() {  # both <state.json> <what it shows> <state> <words>: --check says so and changes nothing
  local was; was=$(calls)
  state "$1"; run 1 --check; row "$2" "$3" "$4"
  [ "$(calls)" = "$was" ] || fail "$2: --check asked Codex to change something"
}
own='"plugins":{"papercut@hov":true,"hov-guard@hov-codex":true}'

if ! PATH="$WORK/node:/usr/bin:/bin" command -v codex >/dev/null; then
  run 0; case "$out" in *'  codex-guard'*) fail "a row on a machine without codex" ;; esac
fi
both '{"plugins":{}}' "nothing installed" missing "hov-guard is not in Codex"
state '{"plugins":{},"refuse":true}'; run 1
row "a marketplace that could not be added" missing "hov-guard is not in Codex"
[ "$(calls)" = 'plugin marketplace add StartupBros-com/hov-stack@codex' ] || fail "it went on after a failed step: $(calls)"
rm "$WORK/user/calls"

state '{"plugins":{},"trust":"untrusted"}'; run 1
row "just installed" missing "hov-guard 0.1.17 is in Codex, which skips it until you approve it"
want=$'plugin marketplace add StartupBros-com/hov-stack@codex\nplugin add hov-guard@hov-codex'
[ "$(calls)" = "$want" ] || fail "Codex was asked for: $(calls)"

both "{$own,\"trust\":\"trusted\"}" "approved" "ok " "hov-guard 0.1.17"
run 1; [ "$(calls)" = "$want" ] || fail "a rerun installed it again"
both "{$own,\"trust\":\"modified\"}" "changed since the approval" missing "Codex refuses every command"
both "{$own,\"trust\":\"trusted\",\"hooks\":false}" "Codex runs no hooks" disabled "turned off in Codex"
both "{$own,\"trust\":\"trusted\",\"hooks\":\"one off\"}" "its hook turned off" disabled "turned off in Codex"
both '{"plugins":{"hov-guard@hov-codex":false}}' "the plugin turned off" disabled "turned off in Codex"
run 1; [ "$(calls)" = "$want" ] || fail "setup turned on what a person had turned off"
both '{"plugins":{"hov-guard@hov":false}}' "the one from main turned off" disabled "turned off in Codex"
run 1; [ "$(calls)" = "$want" ] || fail "setup installed another beside one that a person had turned off"
both '{"plugins":{"hov-guard@hov":false,"hov-guard@hov-codex":true},"trust":"trusted"}' "the one from main turned off, this one on" "ok " "hov-guard 0.1.17"
both '{"plugins":{"hov-guard@hov":true,"hov-guard@hov-codex":true},"trust":"trusted"}' "installed from main" old "codex plugin remove hov-guard@hov, then ./setup"
both "{$own,\"mode\":\"old\"}" "a codex without plugins" skipped "Codex did not say"
both "{$own,\"mode\":\"nolist\"}" "a codex that lists no hooks" skipped "Codex did not say"
both "{$own,\"mode\":\"dies\"}" "a codex whose server stops" skipped "Codex did not say"
echo "ok - setup and hov-guard in Codex"
