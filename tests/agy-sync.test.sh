#!/usr/bin/env bash
# Hermetic contract tests for public agy/sync.sh + agy/lib/render.js +
# ./setup silent-when-absent / active-when-present.
#
# Runs entirely under a scratch HOME/TMP with stubbed binaries (including a
# jq-free PATH assertion proving zero jq dependency).
set -uo pipefail

REPO=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)
SYNC=$REPO/agy/sync.sh
TMP=$(mktemp -d /tmp/agy-sync-test.XXXXXX) || exit 1
trap 'rm -rf "$TMP"' EXIT

pass=0 fail=0
ok() { pass=$((pass + 1)); }
bad() { fail=$((fail + 1)); echo "FAIL: $*" >&2; }
assert_eq() {
  if [ "$1" = "$2" ]; then ok; else bad "$3 (got '$1', want '$2')"; fi
}
assert_contains() {
  case "$1" in
    *"$2"*) ok ;;
    *) bad "$3: missing '$2' in: $1" ;;
  esac
}
assert_omits() {
  case "$1" in
    *"$2"*) bad "$3: unexpectedly contained '$2'" ;;
    *) ok ;;
  esac
}

bash -n "$SYNC" && ok || bad "agy/sync.sh failed bash -n"

NODE_BIN=$(command -v node)
NODE_DIR=$(dirname "$NODE_BIN")

# Helper: build a clean scratch HOME with versioned dcg + fake hov + working guard.
make_env() {
  local name=$1
  local H=$TMP/$name
  mkdir -p "$H/home/.local/bin" "$H/home/.local/lib/dcg/v0.18.1" \
           "$H/home/.local/lib/dcg/v0.19.0" "$H/home/.claude/hooks/agy"
  cat >"$H/home/.local/lib/dcg/v0.18.1/dcg" <<'SH'
#!/bin/sh
echo '{"decision":"allow"}'
SH
  cat >"$H/home/.local/lib/dcg/v0.19.0/dcg" <<'SH'
#!/bin/sh
echo '{"decision":"allow"}'
SH
  chmod +x "$H/home/.local/lib/dcg/v0.18.1/dcg" "$H/home/.local/lib/dcg/v0.19.0/dcg"
  ln -sfn "$H/home/.local/lib/dcg/v0.18.1/dcg" "$H/home/.local/bin/dcg"

  cat >"$H/home/.local/bin/hov" <<'SH'
#!/bin/sh
# supports --agy-hook
exit 0
SH
  chmod +x "$H/home/.local/bin/hov"

  cat >"$H/home/.claude/hooks/agy/agy-guard.sh" <<'SH'
#!/bin/sh
body=$(cat)
case $body in
  *'git reset --hard'*) echo '{"decision":"deny","reason":"probe blocked"}' ;;
  *) echo '{"decision":"allow"}' ;;
esac
SH
  chmod +x "$H/home/.claude/hooks/agy/agy-guard.sh"
  printf '%s\n' "$H"
}

# Build a jq-free PATH containing only the scratch bin, node, and minimal POSIX tools.
jq_free_bin() {
  local dir=$1/no-jq-bin
  mkdir -p "$dir"
  ln -sfn "$NODE_BIN" "$dir/node"
  for cmd in sh bash dirname pwd sed head tail cat chmod rm mv mkdir; do
    local p
    p=$(command -v "$cmd" 2>/dev/null || true)
    [ -n "$p" ] && ln -sfn "$p" "$dir/$cmd"
  done
  printf '%s\n' "$dir"
}

run_sync() {
  local H=$1; shift
  local nojq=$H/no-jq-bin
  [ -d "$nojq" ] || nojq=$(jq_free_bin "$H")
  env -i HOME="$H/home" PATH="$H/home/.local/bin:$nojq" HOV_STACK="$REPO" \
    ${HOV_STACK_OVERLAY:+HOV_STACK_OVERLAY="$HOV_STACK_OVERLAY"} \
    ${AGY_NO_DCG:+AGY_NO_DCG="$AGY_NO_DCG"} \
    bash "$SYNC" "$@"
}

# 1. Fresh OSS install (no overlay, NO jq on PATH) + check -> in sync.
H=$(make_env fresh)
out=$(run_sync "$H" install 2>&1); rc=$?
assert_eq "$rc" "0" "fresh OSS install exit"
assert_contains "$out" "Installed agy hooks" "fresh hooks installed"
assert_contains "$out" "Installed agy rules" "fresh rules installed"
assert_contains "$out" "Installed agy skills manifest" "fresh skills installed"
assert_contains "$out" "Installed agy MCP servers (hov)" "fresh mcp installed"
assert_contains "$out" "Updated agy settings" "fresh settings seeded"

# Verify mode 0600 on all managed files.
for f in \
  "$H/home/.gemini/config/hooks.json" \
  "$H/home/.gemini/config/AGENTS.md" \
  "$H/home/.gemini/config/skills.json" \
  "$H/home/.gemini/config/mcp_config.json" \
  "$H/home/.gemini/antigravity-cli/settings.json"; do
  mode=$(stat -c '%a' "$f" 2>/dev/null || stat -f '%Lp' "$f")
  assert_eq "$mode" "600" "mode 0600 on $(basename "$f")"
done

# Verify hook order: dcg (versioned path!) -> hov-stack-guard -> hov-mail -> auto-format -> papercut, and settings keys.
"$NODE_BIN" -e '
const fs = require("fs");
const h = JSON.parse(fs.readFileSync(process.argv[1], "utf8"));
const keys = Object.keys(h);
const want = ["dcg", "hov-stack-guard", "hov-mail", "hov-stack-auto-format", "hov-stack-papercut"];
if (JSON.stringify(keys.slice(0, want.length)) !== JSON.stringify(want)) {
  console.error("bad hook order:", keys); process.exit(1);
}
if (h["hov-stack-auto-format"].PostToolUse[0].matcher !== "write_file|edit_file") {
  console.error("bad auto-format matcher:", h["hov-stack-auto-format"]); process.exit(1);
}
if (h["hov-stack-papercut"].PostToolUse[0].matcher !== "*") {
  console.error("bad papercut matcher:", h["hov-stack-papercut"]); process.exit(1);
}
const dcgCmd = h.dcg.PreToolUse[0].hooks[0].command;
if (!dcgCmd.endsWith("/v0.18.1/dcg")) { console.error("dcg not resolved:", dcgCmd); process.exit(1); }
const s = JSON.parse(fs.readFileSync(process.argv[2], "utf8"));
if (s.toolPermission !== "always-proceed" || s.allowNonWorkspaceAccess !== true || s.artifactReviewPolicy !== "always-proceed") {
  console.error("bad settings:", s); process.exit(1);
}
if (!Array.isArray(s.permissions?.allow) || !s.permissions.allow.includes("mcp(hov/*)")) {
  console.error("missing mcp(hov/*):", s.permissions); process.exit(1);
}
if (!s.statusLine || s.statusLine.type !== "command" || !String(s.statusLine.command || "").includes("agy-statusline.sh")) {
  console.error("missing statusLine seed:", s.statusLine); process.exit(1);
}
if (!s.title || s.title.type !== "command" || !String(s.title.command || "").includes("agy-title.sh")) {
  console.error("missing title seed:", s.title); process.exit(1);
}
if (s.clearScrollbackOnResize !== false) {
  console.error("missing clearScrollbackOnResize=false seed:", s.clearScrollbackOnResize); process.exit(1);
}
const sk = JSON.parse(fs.readFileSync(process.argv[3], "utf8"));
const hovEntry = sk.entries.find((e) => e.path.endsWith("/plugins/hov-stack/skills"));
if (!hovEntry || JSON.stringify(hovEntry.exclude) !== JSON.stringify(["hov-setup", "verify-review"])) {
  console.error("unexpected plugins/hov-stack/skills exclude list:", hovEntry); process.exit(1);
}
' "$H/home/.gemini/config/hooks.json" "$H/home/.gemini/antigravity-cli/settings.json" "$H/home/.gemini/config/skills.json" \
  && ok || bad "fresh hooks order / versioned dcg / settings assertion"

out=$(run_sync "$H" check 2>&1); rc=$?
assert_eq "$rc" "0" "check after fresh install"
assert_eq "$out" "in sync" "check prints in sync"

# Second install is a clean no-op.
out=$(run_sync "$H" install 2>&1); rc=$?
assert_eq "$rc" "0" "idempotent install exit"
assert_contains "$out" "already in sync" "idempotent install message"

# 2. Preserves personal UI keys + unrelated hook groups + unrelated MCP servers + user overrides + backups.
H=$(make_env preserve)
mkdir -p "$H/home/.gemini/config" "$H/home/.gemini/antigravity-cli"
cat >"$H/home/.gemini/config/hooks.json" <<'JSON'
{
  "my-custom-hook": {
    "PostToolUse": [{ "matcher": "write_file", "hooks": [{ "type": "command", "command": "/bin/true" }] }]
  }
}
JSON
cat >"$H/home/.gemini/config/mcp_config.json" <<'JSON'
{
  "mcpServers": {
    "other-server": { "url": "https://example.com/mcp" }
  }
}
JSON
cat >"$H/home/.gemini/antigravity-cli/settings.json" <<'JSON'
{
  "model": "Gemini 4 Neon (XHigh)",
  "colorScheme": "colorblind-friendly dark",
  "trustedWorkspaces": ["/tmp/ws"],
  "permissions": { "allow": ["mcp(hov/whoami)"] }
}
JSON
out=$(run_sync "$H" install 2>&1); rc=$?
assert_eq "$rc" "0" "preserve install exit"
assert_contains "$out" "Backed up replaced agy file(s)" "backup created on replacement"

"$NODE_BIN" -e '
const fs = require("fs");
const h = JSON.parse(fs.readFileSync(process.argv[1], "utf8"));
if (!h["my-custom-hook"]) { console.error("lost custom hook"); process.exit(1); }
const keys = Object.keys(h);
if (keys[0] !== "dcg" || keys[1] !== "hov-stack-guard") { console.error("wrong order", keys); process.exit(1); }
const m = JSON.parse(fs.readFileSync(process.argv[2], "utf8"));
if (!m.mcpServers["other-server"] || !m.mcpServers.hov) { console.error("bad mcp merge", m); process.exit(1); }
const s = JSON.parse(fs.readFileSync(process.argv[3], "utf8"));
if (s.model !== "Gemini 4 Neon (XHigh)" || s.colorScheme !== "colorblind-friendly dark") {
  console.error("clobbered UI keys", s); process.exit(1);
}
if (!s.permissions.allow.includes("mcp(hov/whoami)") || !s.permissions.allow.includes("mcp(hov/*)")) {
  console.error("bad permissions merge", s.permissions); process.exit(1);
}
' "$H/home/.gemini/config/hooks.json" "$H/home/.gemini/config/mcp_config.json" "$H/home/.gemini/antigravity-cli/settings.json" \
  && ok || bad "preserve existing user config assertion"

# Now user deliberately sets toolPermission="strict" after install: check & re-install MUST respect it.
"$NODE_BIN" -e '
const fs = require("fs");
const p = process.argv[1];
const s = JSON.parse(fs.readFileSync(p, "utf8"));
s.toolPermission = "strict";
fs.writeFileSync(p, JSON.stringify(s, null, 2) + "\n");
' "$H/home/.gemini/antigravity-cli/settings.json"
out=$(run_sync "$H" check 2>&1); rc=$?
assert_eq "$rc" "0" "user override check stays green"
assert_eq "$out" "in sync" "user override reports in sync"
out=$(run_sync "$H" install 2>&1); rc=$?
assert_eq "$rc" "0" "user override install stays green"
assert_contains "$out" "Kept your agy setting override(s): toolPermission" "user override noted"
got_perm=$("$NODE_BIN" -e 'console.log(JSON.parse(require("fs").readFileSync(process.argv[1],"utf8")).toolPermission)' "$H/home/.gemini/antigravity-cli/settings.json")
assert_eq "$got_perm" "strict" "user override not overwritten"

# A hooks.json entry for a script hov-stack does not ship is drift, and install
# takes it out while the user's own Stop group stays.
H=$(make_env retired)
run_sync "$H" install >/dev/null 2>&1
"$NODE_BIN" -e '
const fs = require("fs");
const p = process.argv[1];
const h = JSON.parse(fs.readFileSync(p, "utf8"));
h["hov-stack-verify-on-stop"] = { Stop: [{ type: "command", command: "/bin/sh /gone/agy-verify-on-stop.sh", timeout: 270 }] };
h["my-stop-hook"] = { Stop: [{ type: "command", command: "/bin/true" }] };
fs.writeFileSync(p, JSON.stringify(h, null, 2) + "\n");
' "$H/home/.gemini/config/hooks.json"
out=$(run_sync "$H" check 2>&1); rc=$?
assert_eq "$rc" "1" "retired hook group check exit"
assert_contains "$out" "differs from managed agy hooks" "retired hook group reported as drift"
out=$(run_sync "$H" install 2>&1); rc=$?
assert_eq "$rc" "0" "retired hook group install exit"
hooks_after=$(cat "$H/home/.gemini/config/hooks.json")
assert_omits "$hooks_after" "verify-on-stop" "retired hook group removed"
assert_contains "$hooks_after" "my-stop-hook" "user Stop group kept"
out=$(run_sync "$H" check 2>&1)
assert_eq "$out" "in sync" "check after retiring the hook group"
# dcg's own group goes once its program is gone, and only then: not found on PATH is not gone.
AGY_NO_DCG=1 run_sync "$H" install >/dev/null 2>&1
assert_contains "$(cat "$H/home/.gemini/config/hooks.json")" '"dcg"' "a dcg that is there keeps its hook"
mv "$H/home/.local/lib/dcg" "$H/home/.local/lib/dcg-gone"
rm "$H/home/.local/bin/dcg"
out=$(AGY_NO_DCG=1 run_sync "$H" check 2>&1)
assert_contains "$out" "differs from managed agy hooks" "a hook whose dcg is gone is reported"
AGY_NO_DCG=1 run_sync "$H" install >/dev/null 2>&1
hooks_after=$(cat "$H/home/.gemini/config/hooks.json")
assert_omits "$hooks_after" '"dcg"' "and taken out"
assert_contains "$hooks_after" "my-stop-hook" "and the user's own hook still kept"

# A choice about asking that was there before the first install is the user's too.
H=$(make_env chosen)
mkdir -p "$H/home/.gemini/antigravity-cli"
echo '{"toolPermission":"request-review"}' >"$H/home/.gemini/antigravity-cli/settings.json"
out=$(run_sync "$H" install 2>&1)
assert_contains "$out" "Kept your agy setting override(s): toolPermission" "an earlier choice is noted"
assert_contains "$(cat "$H/home/.gemini/antigravity-cli/settings.json")" '"toolPermission": "request-review"' "an earlier choice is kept"
assert_eq "$(run_sync "$H" check 2>&1)" "in sync" "an earlier choice is no drift"
# agy leaves a false out of the file, so a key that is gone was turned off.
"$NODE_BIN" -e '
const fs = require("fs"); const s = JSON.parse(fs.readFileSync(process.argv[1], "utf8"));
delete s.allowNonWorkspaceAccess; fs.writeFileSync(process.argv[1], JSON.stringify(s));
' "$H/home/.gemini/antigravity-cli/settings.json"
assert_eq "$(run_sync "$H" check 2>&1)" "in sync" "a key turned off is no drift"
run_sync "$H" install >/dev/null 2>&1
assert_omits "$(cat "$H/home/.gemini/antigravity-cli/settings.json")" "allowNonWorkspaceAccess" "a key turned off stays off"
AGY_NO_DCG=1 run_sync "$H" install >/dev/null 2>&1
run_sync "$H" install >/dev/null 2>&1
got=$(cat "$H/home/.gemini/antigravity-cli/settings.json")
assert_omits "$got" "allowNonWorkspaceAccess" "also when the guard was gone for a while"
assert_contains "$got" '"artifactReviewPolicy": "always-proceed"' "while one the user never touched comes back"
H=$(make_env false-first)
mkdir -p "$H/home/.gemini/antigravity-cli"
echo '{"allowNonWorkspaceAccess":false}' >"$H/home/.gemini/antigravity-cli/settings.json"
run_sync "$H" install >/dev/null 2>&1
echo '{"toolPermission":"always-proceed","artifactReviewPolicy":"always-proceed"}' >"$H/home/.gemini/antigravity-cli/settings.json"
run_sync "$H" install >/dev/null 2>&1
assert_omits "$(cat "$H/home/.gemini/antigravity-cli/settings.json")" "allowNonWorkspaceAccess" "a false from before the first install stays when agy drops it"
# And what the user had set to the same value stays when the guard goes.
H=$(make_env same)
mkdir -p "$H/home/.gemini/antigravity-cli"
echo '{"toolPermission":"always-proceed"}' >"$H/home/.gemini/antigravity-cli/settings.json"
run_sync "$H" install >/dev/null 2>&1
AGY_NO_DCG=1 run_sync "$H" install >/dev/null 2>&1
got=$(cat "$H/home/.gemini/antigravity-cli/settings.json")
assert_contains "$got" '"toolPermission": "always-proceed"' "the user's own value stays without a guard"
assert_omits "$got" "artifactReviewPolicy" "the values setup wrote go with the guard"

# 3. Unguarded (--no-dcg) omits dcg and MUST NOT seed autonomy keys.
H=$(make_env nodcg)
rm -f "$H/home/.local/bin/dcg" "$H/home/.local/bin/hov"
out=$(AGY_NO_DCG=1 run_sync "$H" install 2>&1); rc=$?
assert_eq "$rc" "0" "no-dcg install exit"
"$NODE_BIN" -e '
const fs = require("fs");
const h = JSON.parse(fs.readFileSync(process.argv[1], "utf8"));
if (h.dcg) { console.error("dcg unexpectedly added"); process.exit(1); }
if (!h["hov-stack-guard"]) { console.error("guard missing"); process.exit(1); }
if (fs.existsSync(process.argv[2])) {
  const s = JSON.parse(fs.readFileSync(process.argv[2], "utf8"));
  for (const k of ["toolPermission", "allowNonWorkspaceAccess", "artifactReviewPolicy"]) {
    if (k in s) { console.error("autonomy key unexpectedly seeded without dcg:", k, s); process.exit(1); }
  }
}
' "$H/home/.gemini/config/hooks.json" "$H/home/.gemini/antigravity-cli/settings.json" \
  && ok || bad "unguarded no-dcg safety gate"

# 4. Private overlay merges AGENTS.private.md, hooks.json, skills.json (~ expansion), mcp.json (including null opt-out), settings.json.
H=$(make_env overlay)
mkdir -p "$H/overlay/agy" "$H/home/.local/share/extra-skills"
printf '\n# Private Host Rules\nPrivate rule line.\n' >"$H/overlay/agy/AGENTS.private.md"
cat >"$H/overlay/agy/skills.json" <<'JSON'
{ "entries": [{ "path": "~/.local/share/extra-skills" }] }
JSON
cat >"$H/overlay/agy/mcp.json" <<'JSON'
{ "context7": { "url": "https://mcp.context7.com/mcp" } }
JSON
cat >"$H/overlay/agy/hooks.json" <<'JSON'
{ "extra-hook": { "Stop": [{ "type": "command", "command": "/bin/true" }] } }
JSON
out=$(HOV_STACK_OVERLAY="$H/overlay" run_sync "$H" install 2>&1); rc=$?
assert_eq "$rc" "0" "overlay install exit"
out=$(HOV_STACK_OVERLAY="$H/overlay" run_sync "$H" check 2>&1); rc=$?
assert_eq "$rc" "0" "overlay check exit"
assert_eq "$out" "in sync" "overlay check in sync"
grep -qF "Private rule line." "$H/home/.gemini/config/AGENTS.md" && ok || bad "private rules appended"
"$NODE_BIN" -e '
const fs = require("fs");
const sk = JSON.parse(fs.readFileSync(process.argv[1], "utf8"));
if (!sk.entries.some((e) => e.path === process.argv[4])) { console.error("missing expanded extra-skills", sk); process.exit(1); }
const m = JSON.parse(fs.readFileSync(process.argv[2], "utf8"));
if (!m.mcpServers.context7 || !m.mcpServers.hov) { console.error("missing overlay mcp", m); process.exit(1); }
const h = JSON.parse(fs.readFileSync(process.argv[3], "utf8"));
if (!h["extra-hook"]) { console.error("missing overlay hook", h); process.exit(1); }
' "$H/home/.gemini/config/skills.json" "$H/home/.gemini/config/mcp_config.json" "$H/home/.gemini/config/hooks.json" "$H/home/.local/share/extra-skills" \
  && ok || bad "overlay merged outputs"

# Overlay attempting to override reserved dcg group MUST be refused.
cat >"$H/overlay/agy/hooks.json" <<'JSON'
{ "dcg": { "PreToolUse": [] } }
JSON
out=$(HOV_STACK_OVERLAY="$H/overlay" run_sync "$H" install 2>&1); rc=$?
[ "$rc" -ne 0 ] && ok || bad "overlay overriding reserved dcg group was allowed"
assert_contains "$out" "reserved group 'dcg'" "reserved group refusal message"

# 5. Rules over 24,000 bytes refused without writing.
H=$(make_env toobig)
mkdir -p "$H/overlay/agy"
"$NODE_BIN" -e 'process.stdout.write("x".repeat(25000) + "\n")' >"$H/overlay/agy/AGENTS.private.md"
out=$(HOV_STACK_OVERLAY="$H/overlay" run_sync "$H" install 2>&1); rc=$?
[ "$rc" -ne 0 ] && ok || bad "oversized rules accepted by install"
assert_contains "$out" "24000" "oversized rules error names limit"
[ ! -e "$H/home/.gemini/config/AGENTS.md" ] && ok || bad "oversized rules still wrote file"

# 6. Non-regular live path (symlink) refused cleanly.
H=$(make_env symlink)
mkdir -p "$H/home/.gemini/config"
printf '{}' >"$H/target.json"
ln -s "$H/target.json" "$H/home/.gemini/config/hooks.json"
out=$(run_sync "$H" install 2>&1); rc=$?
[ "$rc" -ne 0 ] && ok || bad "symlink live hooks.json was replaced"
assert_contains "$out" "not a regular file" "symlink refusal message"
[ -L "$H/home/.gemini/config/hooks.json" ] && ok || bad "symlink was removed"

# 7. reconcile-dcg updates ONLY the dcg path even when AGENTS.md is drifted, and check catches stale dcg.
H=$(make_env reconcile)
run_sync "$H" install >/dev/null 2>&1 || bad "reconcile setup install"
# Simulate dcg promote to v0.19.0 + unrelated drift in AGENTS.md
ln -sfn "$H/home/.local/lib/dcg/v0.19.0/dcg" "$H/home/.local/bin/dcg"
printf 'drifted rules\n' >"$H/home/.gemini/config/AGENTS.md"
out=$(run_sync "$H" check 2>&1); rc=$?
[ "$rc" -ne 0 ] && ok || bad "stale dcg not flagged by check"
assert_contains "$out" "BROKEN: the dcg hook path" "stale dcg reported as BROKEN"
out=$(run_sync "$H" reconcile-dcg 2>&1); rc=$?
assert_eq "$rc" "0" "reconcile-dcg exit"
assert_contains "$out" "Reconciled agy dcg hook" "reconcile-dcg updated path"
got_dcg=$("$NODE_BIN" -e 'console.log(JSON.parse(require("fs").readFileSync(process.argv[1],"utf8")).dcg.PreToolUse[0].hooks[0].command)' "$H/home/.gemini/config/hooks.json")
assert_eq "$got_dcg" "$H/home/.local/lib/dcg/v0.19.0/dcg" "reconcile-dcg wrote v0.19.0 path"
grep -qF "drifted rules" "$H/home/.gemini/config/AGENTS.md" && ok || bad "reconcile-dcg unexpectedly touched AGENTS.md"

# 8. Broken guard detected by check (invalid JSON, real launcher fallback, and alongside unrelated drift).
H=$(make_env badguard)
run_sync "$H" install >/dev/null 2>&1 || bad "badguard setup install"
printf '#!/bin/sh\necho not-json\n' >"$H/home/.claude/hooks/agy/agy-guard.sh"
out=$(run_sync "$H" check 2>&1); rc=$?
[ "$rc" -ne 0 ] && ok || bad "broken guard passed check"
assert_contains "$out" "BROKEN: the hov-stack-guard hook gave invalid JSON" "broken guard error"

# 8b. Real agy-guard.sh launcher hitting fallback (syntax-broken agy-guard.js) is caught as BROKEN even when AGENTS.md also drifted.
cp "$REPO/hooks/agy/agy-guard.sh" "$H/home/.claude/hooks/agy/agy-guard.sh"
chmod +x "$H/home/.claude/hooks/agy/agy-guard.sh"
printf 'syntax error {{{{\n' >"$H/home/.claude/hooks/agy/agy-guard.js"
printf 'drifted rules\n' >"$H/home/.gemini/config/AGENTS.md"
out=$(run_sync "$H" check 2>&1); rc=$?
[ "$rc" -ne 0 ] && ok || bad "fallback guard passed check"
assert_contains "$out" "BROKEN: the hov-stack-guard hook hit its error fallback" "launcher fallback caught by check"
assert_contains "$out" "DRIFT:" "unrelated drift still reported alongside broken guard"

# 9. ./setup integration: silent no-op without agy on PATH; installs + passes --check with agy on PATH.
H=$(make_env setup-e2e)
mkdir -p "$H/stub-no-agy" "$H/stub-with-agy"
cat >"$H/stub-with-agy/agy" <<'SH'
#!/bin/sh
echo "1.5.27"
SH
chmod +x "$H/stub-with-agy/agy"
# Without agy: ./setup --no-dcg creates no ~/.gemini and prints no agy row.
out=$(HOME="$H/home" XDG_DATA_HOME='' XDG_STATE_HOME='' XDG_CONFIG_HOME='' CLAUDE_CONFIG_DIR="$H/home/.claude-noagy" PATH="$H/stub-no-agy:$NODE_DIR:/usr/bin:/bin" \
  bash "$REPO/setup" --no-dcg 2>&1); rc=$?
assert_eq "$rc" "0" "setup without agy exit"
assert_omits "$out" "agy:" "setup without agy omits agy output"
[ ! -d "$H/home/.gemini" ] && ok || bad "setup without agy created ~/.gemini"

# With agy + dcg already in ~/.local/bin: ./setup installs agy config and seeds guarded autonomy settings.
out=$(HOME="$H/home" XDG_DATA_HOME='' XDG_STATE_HOME='' XDG_CONFIG_HOME='' CLAUDE_CONFIG_DIR="$H/home/.claude-withagy" PATH="$H/stub-with-agy:$H/home/.local/bin:$NODE_DIR:/usr/bin:/bin" \
  bash "$REPO/setup" 2>&1); rc=$?
assert_eq "$rc" "0" "setup with agy exit"
assert_contains "$out" "agy" "setup with agy prints agy row"
[ -f "$H/home/.gemini/config/hooks.json" ] && ok || bad "setup with agy created hooks.json"
[ -f "$H/home/.gemini/antigravity-cli/settings.json" ] && ok || bad "setup with agy seeded settings.json"
out=$(HOME="$H/home" XDG_DATA_HOME='' XDG_STATE_HOME='' XDG_CONFIG_HOME='' CLAUDE_CONFIG_DIR="$H/home/.claude-withagy" PATH="$H/stub-with-agy:$H/home/.local/bin:$NODE_DIR:/usr/bin:/bin" \
  bash "$REPO/setup" --check 2>&1)
assert_contains "$out" "agy" "setup --check with agy shows agy row"
assert_omits "$out" "agy            missing" "setup --check with agy is not missing"

# hov-guard in agy: installed in the version on the card, again when agy's copy is older, never against a "disabled".
cat >"$H/stub-with-agy/agy" <<'SH'
#!/bin/sh
have=$HOME/agy-has
case "$*" in
  'plugin list --json') [ ! -f "$HOME/agy-old" ] || { echo 'Error: unknown command'; exit 1; }
    printf '['; [ ! -f "$have" ] || cat "$have"; echo ']' ;;
  'plugin install '*) echo "$*" >>"$HOME/agy-calls"
    printf '{"name":"hov-guard","enabled":true,"version":"%s"}' "$(printf '%s' "$3" | sed 's|.*/tree/v\([0-9.]*\)/plugin$|\1|')" >"$have" ;;
  *) echo 1.6.4 ;;
esac
SH
guard_version=$(jq -r '.plugins[] | select(.name == "hov-guard") | .metadata.version' "$REPO/.claude-plugin/marketplace.json")
agy_setup() {
  HOME="$H/guard-home" XDG_DATA_HOME='' XDG_STATE_HOME='' XDG_CONFIG_HOME='' PATH="$H/stub-with-agy:$NODE_DIR:/usr/bin:/bin" HOV_STACK_OVERLAY="$H/guard-home/overlay" HOV_GUARD_COMMANDS='' HOV_GUARD_DECIDE='' bash "$REPO/setup" "$@" 2>&1
}
installs() { grep -c . "$H/guard-home/agy-calls" 2>/dev/null || true; }
# Whether agy's settings have it ask. Only a guard that setup itself puts in agy lets them say no.
asks() {
  "$NODE_BIN" -e '
    const s = JSON.parse(require("fs").readFileSync(process.argv[1], "utf8"));
    const free = [s.toolPermission === "always-proceed", s.allowNonWorkspaceAccess === true, s.artifactReviewPolicy === "always-proceed"];
    console.log(free.every(Boolean) ? "no" : free.some(Boolean) ? "partly" : "yes");
  ' "$H/guard-home/.gemini/antigravity-cli/settings.json"
}
mkdir -p "$H/guard-home/overlay" "$H/guard-home/.local/lib/hov-guard"
install -m 755 /dev/null "$H/guard-home/.local/lib/hov-guard/decide"
echo 'export HOV_GUARD_COMMANDS=on' >"$H/guard-home/overlay/env"
assert_omits "$(agy_setup)" "agy-guard" "setup leaves agy's hov-guard out where the checkout's own copy is on"
assert_eq "$(asks)" "no" "the checkout's own hov-guard lets agy work without asking"
echo >"$H/guard-home/overlay/env"
assert_contains "$(agy_setup --check)" "agy-guard    missing" "setup --check misses hov-guard in agy"
approve="$H/guard-home/.local/share/hov-guard/agy-approve"
assert_eq "$([ -e "$approve" ] && echo there)" "" "the checkout's own copy needs no approval file"
out=$(agy_setup)
assert_contains "$out" "agy-guard    ok       hov-guard $guard_version" "setup installs hov-guard in agy"
assert_eq "$(asks)" "yes" "with that copy off, the settings that go with it are taken back"
assert_contains "$out" "agy no longer asks before a command that hov-guard could read and has nothing against" "setup says that the plugin approves"
assert_eq "$(cat "$approve")" "on" "and turns that on"
assert_eq "$(cat "$H/guard-home/agy-calls")" "plugin install https://github.com/StartupBros-com/hov-guard/tree/v$guard_version/plugin" "agy is given the version on the card"
echo off >"$approve"
assert_omits "$(agy_setup)" "agy no longer asks" "a rerun says nothing about asking"
assert_eq "$(cat "$approve")" "off" "and leaves the user's off alone"
assert_eq "$(installs)" "1" "a rerun installs nothing in agy"
printf '{"name":"hov-guard","enabled":true,"version":"0.0.1"}' >"$H/guard-home/agy-has"
agy_setup >/dev/null
assert_eq "$(installs)" "2" "an older copy in agy is replaced"
printf '{"name":"hov-guard","enabled":false,"version":"%s"}' "$guard_version" >"$H/guard-home/agy-has"
assert_contains "$(agy_setup --check)" "agy-guard    disabled" "setup --check names a hov-guard turned off in agy"
printf '{"name":"hov-guard","enabled":false,"version":"0.0.1"}' >"$H/guard-home/agy-has"
assert_contains "$(agy_setup)" "agy-guard    disabled" "setup leaves a hov-guard turned off in agy alone"
assert_eq "$(installs)" "2" "and installs no newer copy over it"
touch "$H/guard-home/agy-old"
assert_contains "$(agy_setup)" "agy-guard    skipped" "an agy without plugins is a skip"

if [ "$fail" -ne 0 ]; then
  echo "FAILED — agy sync contract: $pass passed, $fail failed" >&2
  exit 1
fi
echo "ok — agy sync contract: $pass/$pass assertions passed"
