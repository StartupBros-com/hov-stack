#!/usr/bin/env bash
# Which model a headless root on the local gateway asks for (dotfiles#1691,
# hov-stack#597): `fable` by default, and nothing at all when the caller, an
# account header, another backend or a scoped settings file already chose.
# claude-loop.sh passes the array straight to `claude -p`, so a wrong answer
# here silently replaces a pinned model or a paid backend.
# No-Claim Boundary: sources the lib with a throwaway HOME and repo; no gateway
# and no claude process.
set -uo pipefail
ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
TMP=$(mktemp -d /tmp/headless-gateway-test.XXXXXX) || exit 1
trap 'rm -rf "$TMP"' EXIT
export HOME="$TMP/home" CLAUDE_CONFIG_DIR="$TMP/home/.claude"
mkdir -p "$CLAUDE_CONFIG_DIR" "$TMP/repo/.claude"
git -C "$TMP/repo" init -q -b main
cd "$TMP/repo" || exit 1

pass=0 fail=0
is() { # name got want
  if [ "$2" = "$3" ]; then pass=$((pass + 1)); else fail=$((fail + 1)); echo "FAIL: $1: got '$2', want '$3'" >&2; fi
}

# shellcheck source=../scripts/lib/headless-gateway-model.sh
source "$ROOT/scripts/lib/headless-gateway-model.sh"

# args [VAR=value ...]: the arguments chosen on the local gateway, with every
# other route variable empty unless the case sets it.
args() (
  for key in ANTHROPIC_MODEL ANTHROPIC_CUSTOM_HEADERS ANTHROPIC_DEFAULT_FABLE_MODEL ANTHROPIC_DEFAULT_OPUS_MODEL \
    ANTHROPIC_DEFAULT_SONNET_MODEL ANTHROPIC_DEFAULT_HAIKU_MODEL CLAUDE_CODE_USE_BEDROCK CLAUDE_CODE_USE_VERTEX \
    CLAUDE_CODE_USE_FOUNDRY CLAUDE_CODE_USE_ANTHROPIC_AWS CLAUDE_CODE_USE_ANTHROPIC_GOOGLE_CLOUD CLAUDE_CODE_USE_MANTLE \
    CLAUDE_CODE_USE_GATEWAY CLAUDE_CODE_PROJECT_DIR_NAME CLAUDE_CODE_HOST_GATEWAY_LINEAGE; do unset "$key"; done
  export ANTHROPIC_BASE_URL=http://127.0.0.1:8788
  for pair in "$@"; do export "${pair?}"; done
  headless_gateway_model_args
  printf '%s' "${HEADLESS_GATEWAY_MODEL_ARGS[*]}"
)

for gateway in http://127.0.0.1:8788 http://localhost:8788/ 'http://[::1]:8788'; do
  is "default on $gateway" "$(args "ANTHROPIC_BASE_URL=$gateway")" '--model fable'
done
printf '{"model":"claude-bccf-route-codex-pool-astra[1m]"}\n' > "$CLAUDE_CONFIG_DIR/settings.json"
is 'the picker model gives way, its 1m context opt-in stays' "$(args)" '--model fable[1m]'
rm "$CLAUDE_CONFIG_DIR/settings.json"

is 'pinned model' "$(args ANTHROPIC_MODEL=claude-opus-5-5)" ''
is 'pinned sonnet role' "$(args ANTHROPIC_DEFAULT_SONNET_MODEL=claude-sonnet-5-5)" ''
is 'pinned fable role' "$(args ANTHROPIC_DEFAULT_FABLE_MODEL=claude-fable-5-1)" ''
is 'account header, any case, after another header' \
  "$(args "ANTHROPIC_CUSTOM_HEADERS=x-client-note: fixture"$'\n'"X-Hov-Router-Account-Id: pinned-fixture")" ''
is 'an unrelated header keeps the default' "$(args 'ANTHROPIC_CUSTOM_HEADERS=x-client-note: fixture')" '--model fable'
is 'foreign gateway' "$(args ANTHROPIC_BASE_URL=https://api.anthropic.com)" ''
is 'another provider' "$(args CLAUDE_CODE_USE_BEDROCK=1)" ''

scoped() { printf '%s\n' "$2" > .claude/settings.local.json; is "scoped $1" "$(args)" "$3"; }
scoped 'model pin' '{"model":"claude-opus-5-5"}' ''
scoped 'account header' '{"env":{"ANTHROPIC_CUSTOM_HEADERS":"x-hov-router-account-id: pinned-fixture"}}' ''
scoped 'backend' '{"env":{"ANTHROPIC_BASE_URL":"https://api.anthropic.com"}}' ''
scoped 'fable role pin' '{"env":{"ANTHROPIC_DEFAULT_FABLE_MODEL":"claude-fable-5-1"}}' ''
scoped 'unreadable settings' '{invalid settings' ''
scoped 'harmless settings' '{"permissions":{"deny":["Bash(git push --force:*)"]}}' '--model fable'

echo "headless-gateway-model: $pass passed, $fail failed"
[ "$fail" = 0 ]
