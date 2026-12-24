#!/usr/bin/env bash
# Hermetic tests for unit-failure-alert.sh and the harness-unit-failure-alert@
# wiring (issue #476).
#
# The guarantee this suite exists to protect is "a failed unit actually pages".
# Its most important case is therefore the DEPLOY-SHAPED one (case 8): every
# other case injects a stub notifier, and a suite made only of stubbed cases is
# exactly how tokscale-timeout-alert.py shipped a bare `discord-notify` PATH
# lookup that resolved to nothing in production while its tests stayed green.
# Stubs prove the logic; case 8 proves the wiring.
#
# Two rules this suite follows so it cannot manufacture the world it tests:
#   - Never reconstruct one of the script's private conventions (the stamp
#     filename, the NOTIFY default) by parsing source text or rebuilding the
#     name. Read what the script actually did, or run it for real.
#   - Every planted negative must be inverted against the real source at least
#     once, to confirm it can fail.
set -euo pipefail
ROOT=$(git rev-parse --show-toplevel); cd "$ROOT"
TMP=$(mktemp -d /tmp/unit-failure-alert-test.XXXXXX) || exit 1; trap 'rm -rf "$TMP"' EXIT
unset MONITOR_UNIT MONITOR_INVOCATION_ID MONITOR_SERVICE_RESULT MONITOR_EXIT_STATUS
mkdir -p "$TMP/bin" "$TMP/stamps"

SCRIPT=scripts/unit-failure-alert.sh
pass=0 fail=0
ok()  { pass=$((pass + 1)); echo "  ok: $*"; }
bad() { fail=$((fail + 1)); echo "FAIL: $*" >&2; }

# ── stubs ───────────────────────────────────────────────────────────────────
# systemctl answers the property reads the script makes; anything else is an
# unexpected call and exits 92 so a silent grammar change is caught. Note the
# ${VAR-default} form (no colon) on InvocationID: exporting it EMPTY is how the
# no-invocation fallback path gets exercised.
cat > "$TMP/bin/systemctl" <<'EOF'
#!/usr/bin/env bash
case "$*" in
  "--user show "*" -p Result --value")                printf '%s\n' "${TEST_RESULT:-exit-code}" ;;
  "--user show "*" -p ExecMainStatus --value")        printf '%s\n' "${TEST_STATUS:-1}" ;;
  "--user show "*" -p ExecMainExitTimestamp --value") printf '%s\n' "${TEST_STAMP-Wed 2026-08-26 03:48:11 EDT}" ;;
  "--user show "*" -p InvocationID --value")          printf '%s\n' "${TEST_INVOCATION-f9b7ae2557204e71900a7d4d69f7784d}" ;;
  *) exit 92 ;;
esac
EOF
cat > "$TMP/bin/journalctl" <<'EOF'
#!/usr/bin/env bash
printf 'JOURNALARGS:%s\n' "$*" >>"${TEST_JARGS:-/dev/null}"
if [ "${TEST_JOURNAL_HANG:-0}" = 1 ]; then
  trap '' TERM
  sleep 8
  exit 124
fi
if [ -n "${TEST_JOURNAL_DELAY:-}" ] && [ ! -f "$TEST_JOURNAL_DELAY" ]; then
  touch "$TEST_JOURNAL_DELAY"
  exit 0
fi
[ "${TEST_JOURNAL_RC:-0}" -eq 0 ] || exit "$TEST_JOURNAL_RC"
if [ -n "${TEST_JOURNAL_FILE:-}" ]; then
  entries=$(cat "$TEST_JOURNAL_FILE")
  lines=20 format=cat fields="" since="" matches=()
  while [ "$#" -gt 0 ]; do
    case $1 in
      -n) lines=$2; shift ;;
      -o) format=$2; shift ;;
      --since) since=${2#@}; shift ;;
      --output-fields=*) fields=${1#--output-fields=} ;;
      *=*) matches+=("$1") ;;
    esac
    shift
  done
  # FIELD=VALUE matches as journalctl applies them: the same field given twice
  # is an OR, different fields are an AND.
  if [ "${#matches[@]}" -gt 0 ]; then
    entries=$(printf '%s\n' "$entries" | jq -c --args '
      (reduce ($ARGS.positional[] | capture("^(?<k>[^=]+)=(?<v>.*)$")) as $p ({}; .[$p.k] += [$p.v])) as $m
      | select(. as $e | $m | to_entries | all(.key as $k | .value | any(. == $e[$k])))' "${matches[@]}")
  fi
  # --since @EPOCH keeps entries at or after it, by their microsecond timestamp.
  if [ -n "$since" ]; then
    entries=$(printf '%s\n' "$entries" | jq -c --argjson s "$since" \
      'select(((.__REALTIME_TIMESTAMP // "0") | tonumber) >= $s * 1000000)')
  fi
  if [ "$format" = json ]; then
    printf '%s\n' "$entries" | tail -n "$lines"
  elif [ -n "$fields" ]; then
    # -o cat --output-fields=F prints F's value per entry, as journalctl does.
    printf '%s\n' "$entries" | tail -n "$lines" | jq -r --arg f "${fields%%,*}" '.[$f] // empty'
  else
    printf '%s\n' "$entries" | tail -n "$lines" | jq -r '.MESSAGE'
  fi
  exit 0
fi
printf '%s\n' "${TEST_JOURNAL-memory push refused: sensitive indicator or symlink found}"
EOF
cat > "$TMP/bin/notify-stub" <<'EOF'
#!/usr/bin/env bash
printf 'ARGS:%s\n' "$*" >>"${TEST_CALLS:?}"
cat >>"${TEST_CALLS:?}"
printf '\n===END===\n' >>"${TEST_CALLS:?}"
[ "${TEST_NOTIFY_FAIL_FIRST:-0}" = 0 ] || [ "$(grep -c '===END===' "$TEST_CALLS")" -gt 1 ] || exit 1
exit "${TEST_NOTIFY_RC:-0}"
EOF
chmod +x "$TMP/bin/systemctl" "$TMP/bin/journalctl" "$TMP/bin/notify-stub"

# Per-case overrides are exported by the caller (in a subshell), never passed as
# extra words here: an assignment arriving via "$@" is NOT re-parsed as an
# assignment, it becomes the command name, so the script silently never runs.
run() {
  PATH="$TMP/bin:$PATH" \
  UNIT_ALERT_TEST_MODE=1 \
  DISCORD_NOTIFY_BIN="${NOTIFY_OVERRIDE:-$TMP/bin/notify-stub}" \
  UNIT_ALERT_STAMP_DIR="$TMP/stamps" \
  TEST_CALLS="$TMP/calls" \
  bash "$SCRIPT" "$1"
}

pages() { grep -c '===END===' "$TMP/calls" 2>/dev/null || echo 0; }
reset() { : >"$TMP/calls"; rm -f "$TMP/stamps"/* 2>/dev/null || true; }

# Rewrite every stamp the script actually created, without knowing its naming
# convention. Hardcoding "$TMP/stamps/<unit>" is how the earlier version of this
# suite silently stopped testing the cooldown when the filename gained a digest.
plant_stamps() {
  local value=$1 f found=0
  for f in "$TMP/stamps"/*; do
    [ -e "$f" ] || continue
    printf '%s\n' "$value" >"$f"; found=$((found + 1))
  done
  [ "$found" -gt 0 ]
}

# ── 1. a failed unit pages, and the page carries the diagnostic ──────────────
reset
run backup-harness.service >/dev/null 2>&1 || bad "1: alerter exited non-zero on a normal failure"
grep -q 'ARGS:--title harness unit FAILED -' "$TMP/calls" \
  && ok "1a: invoked the notifier with a title and stdin body" \
  || bad "1a: notifier argv wrong: $(head -1 "$TMP/calls")"
grep -q 'backup-harness.service failed on' "$TMP/calls" && ok "1b: names the failed unit" || bad "1b: page omits the unit name"
grep -q 'Result=exit-code ExecMainStatus=1' "$TMP/calls" && ok "1c: carries Result and ExecMainStatus" || bad "1c: page omits the status pair"
grep -q 'memory push refused' "$TMP/calls" && ok "1d: carries the journal tail" || bad "1d: page omits the journal tail"
# The whole point of the issue: the operator must not have to go find the probe.
grep -q 'systemctl --user status backup-harness.service' "$TMP/calls" \
  && ok "1e: names the follow-up probe" || bad "1e: page omits the probe command"

# ── 2. PLANTED NEGATIVE: the alerter must never alert on itself ──────────────
# Drop the self-guard and this pages, which in production is a page loop: the
# handler fails, which triggers the handler.
reset
run 'harness-unit-failure-alert@backup-harness.service.service' >/dev/null 2>&1 \
  && ok "2a: self-invocation exits 0" || bad "2a: self-invocation exited non-zero"
[ ! -s "$TMP/calls" ] && ok "2b: self-invocation sent no page" || bad "2b: ALERT LOOP — the alerter paged about itself"

# The guard is suffix-scoped, so a same-prefix unit of a DIFFERENT type is still
# reportable. OnFailure= only ever produces .service, so this cannot widen the
# loop it guards against.
reset
run 'harness-unit-failure-alert@backup-harness.service.timer' >/dev/null 2>&1 || true
[ "$(pages)" -eq 1 ] && ok "2c: self-guard is .service-scoped, not prefix-only" \
  || bad "2c: a same-prefix .timer was wrongly suppressed"

# ── 3. cooldown suppresses a repeat page for the same unit ───────────────────
reset
run backup-harness.service >/dev/null 2>&1
run backup-harness.service >/dev/null 2>&1
[ "$(pages)" -eq 1 ] && ok "3: second failure inside the cooldown did not double-page" \
  || bad "3: cooldown did not suppress (pages: $(pages))"

# ── 4. a different unit is never suppressed by another unit's cooldown ───────
reset
run backup-harness.service >/dev/null 2>&1
run skills-update.service >/dev/null 2>&1
[ "$(pages)" -eq 2 ] && ok "4: cooldown is per-unit, not global" \
  || bad "4: one unit's cooldown swallowed another unit's failure"

# ── 4b. units whose names collapse to the same sanitized filename ────────────
# `tr -c 'A-Za-z0-9._@-' '_'` maps both of these to alpha_beta.service. Without
# a digest on the stamp name, the first would mute the second.
reset
run 'alpha:beta.service' >/dev/null 2>&1
run 'alpha_beta.service' >/dev/null 2>&1
[ "$(pages)" -eq 2 ] && ok "4b: sanitized-name collision does not cross-mute units" \
  || bad "4b: two distinct units shared one cooldown stamp (pages: $(pages))"

# ── 5. an expired cooldown pages again ───────────────────────────────────────
reset
run backup-harness.service >/dev/null 2>&1
plant_stamps 1 || bad "5: no stamp was created to expire"   # epoch 1 = 1970
run backup-harness.service >/dev/null 2>&1
[ "$(pages)" -eq 2 ] && ok "5: an expired cooldown pages again" || bad "5: expired cooldown still suppressed"

# ── 5b. REGRESSION: a leading-zero stamp must not raise an interpreter error ──
# `08` is valid OCTAL to $(( )) and fails evaluation. Measured: at this call site
# that is NOT fatal — the expansion is inside `[ ... ]`, so bash writes to stderr
# and the alerter still pages. So asserting "it paged" is VACUOUS: that holds
# with or without the fix. The real difference is a silently dead cooldown and a
# bash error in the unit log that reads like a bug in the alerter. Assert THAT.
reset
run backup-harness.service >/dev/null 2>&1
plant_stamps 08 || bad "5b: no stamp was created to corrupt"
rc=0
err=$(run backup-harness.service 2>&1 >/dev/null) || rc=$?
[ "$rc" -eq 0 ] && ok "5b: leading-zero stamp did not abort the alerter" \
  || bad "5b: alerter died (exit $rc) on an octal-looking stamp"
grep -q 'value too great for base' <<<"$err" \
  && bad "5b: octal stamp raised a bash arithmetic error: $err" \
  || ok "5b: leading-zero stamp produced no interpreter error"
# The cooldown must still be honoured for that unit rather than silently dying:
# 08 -> 8 (epoch 1970) is far outside the window, so this run pages.
[ "$(pages)" -eq 2 ] && ok "5b: expired octal stamp pages, cooldown still evaluated" \
  || bad "5b: octal stamp swallowed the page (pages: $(pages))"

# ── 5c. a future-dated stamp must not mute an unbounded window ───────────────
# Clock skew or a planted file would otherwise suppress every page until the
# stamp's date arrives.
reset
run backup-harness.service >/dev/null 2>&1
plant_stamps "$(( $(date +%s) + 999999 ))" || bad "5c: no stamp was created"
run backup-harness.service >/dev/null 2>&1
[ "$(pages)" -eq 2 ] && ok "5c: future-dated stamp did not suppress the page" \
  || bad "5c: a future stamp muted the alerter (pages: $(pages))"

# ── 6. PLANTED NEGATIVE: a failed send must not consume the cooldown ─────────
# Stamping before knowing the send worked would let one broken webhook silence
# the next hour of real failures.
reset
( export TEST_NOTIFY_RC=1; run backup-harness.service >/dev/null 2>&1 ) \
  && bad "6a: alerter reported success on a failed send" || ok "6a: failed send exits non-zero"
[ -z "$(ls -A "$TMP/stamps" 2>/dev/null)" ] \
  && ok "6b: failed send left no cooldown stamp" || bad "6b: failed send stamped, silencing the retry"
[ "$(pages)" -eq 2 ] && ok "6c: a failed send is tried once more, not in a loop" || bad "6c: $(pages) sends, expected 2"
run backup-harness.service >/dev/null 2>&1
[ "$(pages)" -eq 3 ] && ok "6d: the next failure after a failed send pages" || bad "6d: the next failure was suppressed"
reset
( export TEST_NOTIFY_FAIL_FIRST=1; run backup-harness.service >/dev/null 2>&1 ) \
  && ok "6e: a send that fails once still reports the failure" || bad "6e: gave up after one failed send"
[ -n "$(ls -A "$TMP/stamps" 2>/dev/null)" ] && ok "6f: the second send starts the cooldown" || bad "6f: no stamp"
reset
( export TEST_NOTIFY_RC=3; run backup-harness.service >/dev/null 2>&1 ) || true
[ "$(pages)" -eq 1 ] && ok "6g: a missing webhook is not tried again" || bad "6g: $(pages) sends, expected 1"
reset
( export TEST_NOTIFY_RC=143; run backup-harness.service >/dev/null 2>&1 ) || true
[ "$(pages)" -eq 2 ] && ok "6h: a killed notifier is tried again" || bad "6h: $(pages) sends, expected 2"

# ── 7. usage and a missing notifier fail loudly, never silently ──────────────
rc=0; PATH="$TMP/bin:$PATH" UNIT_ALERT_TEST_MODE=1 UNIT_ALERT_STAMP_DIR="$TMP/stamps" \
  /usr/bin/bash "$SCRIPT" >/dev/null 2>&1 || rc=$?
[ "$rc" -eq 2 ] && ok "7a: no-argument call exits 2" || bad "7a: no-argument exit was $rc, expected 2"
# Clear the stamps: an earlier case's cooldown must not decide this one, and a
# missing notifier has to be reported on EVERY invocation, cooldown or not.
rm -f "$TMP/stamps"/*
rc=0
err=$(PATH="$TMP/bin:$PATH" UNIT_ALERT_TEST_MODE=1 \
  DISCORD_NOTIFY_BIN="$TMP/bin/does-not-exist" UNIT_ALERT_STAMP_DIR="$TMP/stamps" \
  /usr/bin/bash "$SCRIPT" backup-harness.service 2>&1) || rc=$?
[ "$rc" -ne 0 ] && ok "7b: missing notifier exits non-zero" || bad "7b: missing notifier exited 0"
# It must still say what failed, since this is the path where nothing can page.
grep -q 'backup-harness.service' <<<"$err" && ok "7c: missing notifier still logs the failed unit" \
  || bad "7c: missing notifier lost the diagnostic: $err"

# ── 7d. an unusable cooldown value is reported, not silently ignored ─────────
reset
msg=$( export UNIT_ALERT_COOLDOWN=not-a-number; run backup-harness.service 2>&1 >/dev/null ) || true
grep -q 'UNIT_ALERT_COOLDOWN' <<<"$msg" \
  && ok "7d: unusable cooldown is named on stderr" || bad "7d: bad cooldown was swallowed silently: $msg"
[ "$(pages)" -eq 1 ] && ok "7d: unusable cooldown still pages" || bad "7d: bad cooldown blocked the page"

# ── 8. DEPLOY-SHAPED: the DEFAULT notifier resolves next to the script ───────
# Every case above injects DISCORD_NOTIFY_BIN, so none of them exercise HERE.
# This one copies the script into a scratch directory beside a stub named
# discord-notify.sh, runs it with NO override and with that directory OFF PATH,
# and asserts the sibling stub was executed. It therefore fails if HERE breaks,
# if the default becomes a bare PATH name (the tokscale bug), or if the sibling
# filename changes — none of which source-text parsing can detect.
mkdir -p "$TMP/deploy/lib"
cp "$SCRIPT" "$TMP/deploy/unit-failure-alert.sh"
# The deploy dir is a copy of scripts/, so the sourced timeout helper sits in lib/ beside it.
cp scripts/lib/group-timeout.sh "$TMP/deploy/lib/"
cat > "$TMP/deploy/discord-notify.sh" <<'EOF'
#!/usr/bin/env bash
printf 'SIBLING-NOTIFIER-RAN\n' >>"${TEST_CALLS:?}"
cat >>"${TEST_CALLS:?}"
printf '\n===END===\n' >>"${TEST_CALLS:?}"
EOF
chmod +x "$TMP/deploy/unit-failure-alert.sh" "$TMP/deploy/discord-notify.sh"
reset
rc=0
PATH="$TMP/bin:$PATH" UNIT_ALERT_TEST_MODE=1 UNIT_ALERT_STAMP_DIR="$TMP/stamps" TEST_CALLS="$TMP/calls" \
  /usr/bin/bash "$TMP/deploy/unit-failure-alert.sh" backup-harness.service >/dev/null 2>&1 || rc=$?
[ "$rc" -eq 0 ] && ok "8a: script run from its deploy dir exits 0" || bad "8a: deploy-dir run exited $rc"
grep -q 'SIBLING-NOTIFIER-RAN' "$TMP/calls" \
  && ok "8b: default resolved to the sibling discord-notify.sh (HERE works)" \
  || bad "8b: default notifier did NOT resolve to the script's own directory"
# Without lib/group-timeout.sh beside it the script still pages, but its bounded journal read
# fails (command not found) and the page loses the unit's last lines; only the tail shows it.
grep -qF 'memory push refused: sensitive indicator or symlink found' "$TMP/calls" \
  && ok "8b: deploy-dir page carries the journal tail (lib/ helper sourced beside the script)" \
  || bad "8b: deploy-dir page lost the journal tail; lib/group-timeout.sh did not load beside the script"
# Same run, through a symlink: units invoke ~/.claude/scripts/... which is a
# symlink into the checkout, so readlink -f in HERE is load-bearing.
mkdir -p "$TMP/linkdir"
ln -sf "$TMP/deploy/unit-failure-alert.sh" "$TMP/linkdir/unit-failure-alert.sh"
reset
PATH="$TMP/bin:$PATH" UNIT_ALERT_TEST_MODE=1 UNIT_ALERT_STAMP_DIR="$TMP/stamps" TEST_CALLS="$TMP/calls" \
  /usr/bin/bash "$TMP/linkdir/unit-failure-alert.sh" backup-harness.service >/dev/null 2>&1 || true
grep -q 'SIBLING-NOTIFIER-RAN' "$TMP/calls" \
  && ok "8c: resolves through a symlink to the real sibling" \
  || bad "8c: symlinked invocation lost the sibling notifier"
# And the real repo copy must actually have that sibling present.
[ -x scripts/discord-notify.sh ] \
  && ok "8d: scripts/discord-notify.sh exists and is executable" \
  || bad "8d: the real sibling notifier is missing from the repo"
[ -f scripts/lib/group-timeout.sh ] \
  && ok "8d: scripts/lib/group-timeout.sh exists beside the script" \
  || bad "8d: the sourced timeout helper is missing from the repo"

# ── 8e. the journal tail cannot break out of the Discord code fence ──────────
# The tail is whatever the failing unit last wrote to stdout — attacker-
# influenced. A line containing a triple backtick closes our fence, after which
# @everyone renders as a live mention and pings the server for real.
reset
( export TEST_JOURNAL='oops
```
@everyone click https://evil.example
```bash'
  run backup-harness.service >/dev/null 2>&1 ) || true
fences=$(grep -c '```' "$TMP/calls" || true)
[ "$fences" -eq 2 ] && ok "8e: only our own two fences survive (found $fences)" \
  || bad "8e: journal tail broke out of the code fence (found $fences fence markers, expected 2)"
grep -q '@everyone' "$TMP/calls" \
  && bad "8e: a live @everyone mention reached the page" || ok "8e: @everyone was defanged"

# ── 8f. an ordinary tail is not mangled by the neutralizer ──────────────────
reset
( export TEST_JOURNAL='rsync: connection unexpectedly closed'; run backup-harness.service >/dev/null 2>&1 ) || true
grep -q 'rsync: connection unexpectedly closed' "$TMP/calls" \
  && ok "8f: ordinary journal text passes through unchanged" || bad "8f: neutralizer corrupted ordinary output"

# ── 8g. the journal tail is scoped to the failed invocation ─────────────────
# `journalctl -u <unit> -n 20` is unit HISTORY, and journalctl prints
# oldest-first, so a page can end on a LATER successful run's output. Measured
# on the dev host: the unscoped tail ended with "Finished ... successfully"
# while reporting a FAILURE.
reset
: >"$TMP/jargs"
( export TEST_JARGS="$TMP/jargs"; run backup-harness.service >/dev/null 2>&1 ) || true
grep -q '_SYSTEMD_INVOCATION_ID=' "$TMP/jargs" \
  && ok "8g: journal read is scoped by InvocationID" || bad "8g: journal read was not invocation-scoped: $(cat "$TMP/jargs")"
grep -q 'this invocation' "$TMP/calls" \
  && ok "8g: page labels the tail as invocation-scoped" || bad "8g: page did not label the journal scope"
# When systemd reports no InvocationID the script must fall back AND say so,
# rather than implying a scoping it did not perform.
reset
: >"$TMP/jargs"
( export TEST_INVOCATION=""; export TEST_JARGS="$TMP/jargs"; run backup-harness.service >/dev/null 2>&1 ) || true
grep -q -- '-u backup-harness.service' "$TMP/jargs" \
  && ok "8g: falls back to unit history when no InvocationID" || bad "8g: fallback did not use -u"
grep -q 'may include earlier runs' "$TMP/calls" \
  && ok "8g: fallback is labelled honestly in the page" || bad "8g: unscoped tail was not labelled"

# ── 8h. an unknown exit timestamp is never rendered as the current time ─────
reset
( export TEST_STAMP=""; run backup-harness.service >/dev/null 2>&1 ) || true
grep -q 'at unknown (this alert fired' "$TMP/calls" \
  && ok "8h: unknown exit time is labelled, not silently replaced with now" \
  || bad "8h: page presented a fabricated exit timestamp"

# ── 8i. zero journal lines is an enforced privacy policy, not `-n 0` ────────
reset
: >"$TMP/jargs"
(
  export UNIT_ALERT_JOURNAL_LINES=0
  export TEST_JARGS="$TMP/jargs"
  export TEST_JOURNAL='PRIVATE JOURNAL CONTENT'
  run private-journal.service >/dev/null 2>&1
) || true
[ ! -s "$TMP/jargs" ]   && ok "8i: zero-line privacy policy makes no journalctl call"   || bad "8i: privacy policy still invoked journalctl: $(cat "$TMP/jargs")"
if grep -q 'PRIVATE JOURNAL CONTENT' "$TMP/calls"; then
  bad "8i: private journal content entered the alert body"
else
  ok "8i: private alert body contains no journal content"
fi
grep -q 'journal content suppressed by unit privacy policy' "$TMP/calls"   && ok "8i: privacy omission is labelled in the page"   || bad "8i: privacy-safe page does not explain the omitted journal"

# ── 8j. real wrapper failure survives successful ExecStopPost cleanup ──────
# Only the external JSM/journal/systemctl/notifier boundaries are local stubs.
# Native markers intentionally lack stdout's trusted invocation field: logger
# can exit before journald resolves its cgroup. Its explicit invocation survives.
cat >"$TMP/bin/logger" <<'EOF'
#!/usr/bin/env bash
[ "$*" = --journald ] || exit 92
jq -Rn 'reduce inputs as $line ({}; ($line | index("=")) as $i |
  if $i == null then . else .[$line[:$i]] = $line[$i+1:] end)' >>"${TEST_MARKERS:?}"
EOF
cat >"$TMP/bin/jsm" <<'EOF'
#!/usr/bin/env bash
case "$*" in
  'upgrade --list --json')
    echo '{"updates":['
    for skill in alpha-skill bravo-skill charlie-skill delta-skill; do
      printf '{"name":"%s","pinned":false,"update_available":true},\n' "$skill"
    done
    echo '{"name":"echo-skill","pinned":false,"update_available":true}]}' ;;
  'config show --json') echo '{"values":{"skills":{}}}' ;;
  'upgrade '*-skill)
    printf 'Failed:\n  • %s - User prompt error: IO error: not a terminal\n' "$2"
    echo 'PRIVATE_TOKEN https://discord.com/api/webhooks/PRIVATE_WEBHOOK'
    exit 47 ;;
  *) exit 92 ;;
esac
EOF
chmod +x "$TMP/bin/logger" "$TMP/bin/jsm"
failed_invocation=282b9a9bf6eb486aaa4dc81424feb4db
: >"$TMP/markers"
rc=0
PATH="$TMP/bin:$PATH" TMPDIR="$TMP" INVOCATION_ID="$failed_invocation" \
  JSM_BIN="$TMP/bin/jsm" TEST_MARKERS="$TMP/markers" \
  bash scripts/jsm-auto-update-wrapper.sh >"$TMP/jsm-output" 2>&1 || rc=$?
[ "$rc" -eq 47 ] && ok "8j: real wrapper preserves the failed upgrade exit" \
  || bad "8j: real wrapper returned $rc instead of 47"
jq -Rnc --arg inv "$failed_invocation" 'inputs | {MESSAGE: ., _SYSTEMD_INVOCATION_ID: $inv}' \
  <"$TMP/jsm-output" >"$TMP/journal"
cat "$TMP/markers" >>"$TMP/journal"
for ((i=1; i<=66; i++)); do
  printf 'skills-localize: cleanup %s succeeded\n' "$i"
done | jq -Rnc --arg inv "$failed_invocation" 'inputs | {MESSAGE: ., _SYSTEMD_INVOCATION_ID: $inv}' >>"$TMP/journal"

run_jsm_alert() {
  TEST_INVOCATION="$failed_invocation" TEST_JOURNAL_FILE="$TMP/journal" \
    TEST_JARGS="$TMP/jargs" run jsm-auto-update.service
}
reset
: >"$TMP/jargs"
run_jsm_alert >/dev/null 2>&1 || bad "8j: alerter failed for the cleanup reproduction"
grep -q 'needs manual attention.*terminal' "$TMP/calls" \
  && ok "8j: notifier receives the noninteractive prompt cause after 66 cleanup lines" \
  || bad "8j: cleanup displaced the failure cause in the real notifier body"
if grep -q 'alpha-skill.*bravo-skill.*charlie-skill.*delta-skill.*echo-skill' "$TMP/calls"; then
  ok "8j: notifier names all five affected skills"
else
  bad "8j: affected skill names were lost"
fi
grep -q 'Review.*interactively' "$TMP/calls" && ok "8j: page gives a manual next action" \
  || bad "8j: page has no manual next action"
if grep -Eq 'cleanup|PRIVATE_TOKEN|PRIVATE_WEBHOOK|User prompt error|IO error' "$TMP/calls"; then
  bad "8j: raw JSM output or successful cleanup entered the page"
else
  ok "8j: page uses only the bounded failure summary"
fi
grep -q "JSM_INVOCATION_ID=$failed_invocation" "$TMP/jargs" \
  && ok "8j: summary read is scoped to the exact failed invocation" \
  || bad "8j: no invocation-scoped summary lookup"

# A privacy override must bypass even this structured journal read.
reset
: >"$TMP/jargs"
UNIT_ALERT_JOURNAL_LINES=0 run_jsm_alert >/dev/null 2>&1 || bad "8k: privacy alert failed"
[ ! -s "$TMP/jargs" ] && ok "8k: JSM privacy policy makes zero journal calls" \
  || bad "8k: JSM privacy policy queried the journal"
if grep -Eq 'alpha-skill|manual attention|PRIVATE_' "$TMP/calls"; then
  bad "8k: JSM privacy policy leaked the summary"
else
  ok "8k: privacy alert contains neither summary nor raw output"
fi

reset
rc=0
TEST_NOTIFY_RC=1 run_jsm_alert >/dev/null 2>&1 || rc=$?
[ "$rc" -eq 1 ] && ok "8l: JSM failed delivery is reported" || bad "8l: failed send returned $rc"
[ -z "$(ls -A "$TMP/stamps")" ] && ok "8l: failed summary send consumes no cooldown" \
  || bad "8l: failed summary send stamped cooldown"
run_jsm_alert >/dev/null 2>&1 || bad "8l: JSM retry failed"
[ "$(pages)" -eq 3 ] && ok "8l: failed JSM summary delivery retries" || bad "8l: JSM retry was suppressed"

# OnFailure's context still identifies the failure after a newer successful run.
reset
: >"$TMP/jargs"
MONITOR_UNIT=jsm-auto-update.service MONITOR_INVOCATION_ID="$failed_invocation" \
  MONITOR_SERVICE_RESULT=exit-code MONITOR_EXIT_STATUS=47 \
  TEST_INVOCATION=aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa TEST_RESULT=success TEST_STATUS=0 \
  TEST_JOURNAL_FILE="$TMP/journal" TEST_JARGS="$TMP/jargs" \
  run jsm-auto-update.service >/dev/null 2>&1 || bad "8m: monitored failure alert failed"
grep -q 'needs manual attention' "$TMP/calls" && ok "8m: OnFailure invocation wins over a newer run" \
  || bad "8m: newer InvocationID displaced the failed run"
grep -q 'Result=exit-code ExecMainStatus=47 at unknown' "$TMP/calls" \
  && ok "8m: OnFailure status is preserved without inventing an old exit timestamp" \
  || bad "8m: alert mixed failure identity with newer result/status/time"

reset
MONITOR_UNIT=unrelated.service MONITOR_INVOCATION_ID=aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa \
  MONITOR_SERVICE_RESULT=success MONITOR_EXIT_STATUS=0 run_jsm_alert >/dev/null 2>&1 \
  || bad "8m: unrelated monitor context blocked alert"
grep -q 'needs manual attention' "$TMP/calls" && ok "8m: unrelated monitor context is ignored" \
  || bad "8m: unrelated monitor context changed the invocation"

# Missing/current-unavailable markers never borrow an earlier run's cause.
reset
: >"$TMP/jargs"
TEST_INVOCATION=bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb TEST_JOURNAL_FILE="$TMP/journal" \
  TEST_JARGS="$TMP/jargs" run jsm-auto-update.service >/dev/null 2>&1 \
  || bad "8n: missing marker prevented generic alert"
if grep -q 'no validated failure summary' "$TMP/calls" && ! grep -q 'alpha-skill' "$TMP/calls"; then
  ok "8n: previous invocation marker is never reused"
else
  bad "8n: alert borrowed a previous invocation summary"
fi
grep -q 'Journal: journalctl --user _SYSTEMD_INVOCATION_ID=bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb' "$TMP/calls" \
  && ok "8n: generic JSM fallback gives an invocation-scoped local probe" \
  || bad "8n: generic JSM fallback lost the useful local diagnostic"
reset
: >"$TMP/jargs"
TEST_INVOCATION='' TEST_JOURNAL_FILE="$TMP/journal" TEST_JARGS="$TMP/jargs" \
  run jsm-auto-update.service >/dev/null 2>&1 || bad "8n: absent invocation blocked generic alert"
if [ ! -s "$TMP/jargs" ] && grep -q 'no validated failure summary' "$TMP/calls"; then
  ok "8n: unknown invocation does not search history for a marker"
else
  bad "8n: unknown invocation queried marker history or lost the page"
fi

# Reject malformed/expanded marker values; MESSAGE is never public content.
for mutation in \
  '.JSM_CAUSE = "PRIVATE_CAUSE"' \
  '.JSM_STAGE = ["upgrade", "PRIVATE_STAGE"]' \
  '.JSM_SKILLS = "https://discord.com/api/webhooks/PRIVATE_WEBHOOK"' \
  '.JSM_SKILLS = "a,b,c,d,e,f,g,h,i"' \
  '.JSM_SKILLS = "alpha-skill\n"' \
  '.JSM_SKILLS = null'; do
  reset
  jq -c "$mutation" "$TMP/markers" >"$TMP/invalid-marker"
  TEST_INVOCATION="$failed_invocation" TEST_JOURNAL_FILE="$TMP/invalid-marker" \
    run jsm-auto-update.service >/dev/null 2>&1 || bad "8o: malformed marker blocked generic alert"
  if grep -q 'no validated failure summary' "$TMP/calls" && ! grep -Eq 'PRIVATE_|alpha-skill' "$TMP/calls"; then
    ok "8o: rejects malformed marker ($mutation)"
  else
    bad "8o: malformed marker entered alert ($mutation)"
  fi
done
reset
jq -c '.MESSAGE = "PRIVATE_TOKEN https://discord.com/api/webhooks/PRIVATE_WEBHOOK"' "$TMP/markers" >"$TMP/arbitrary-message"
TEST_INVOCATION="$failed_invocation" TEST_JOURNAL_FILE="$TMP/arbitrary-message" \
  run jsm-auto-update.service >/dev/null 2>&1 || bad "8o: valid fields blocked by arbitrary MESSAGE"
if grep -q 'needs manual attention' "$TMP/calls" && ! grep -q 'PRIVATE_' "$TMP/calls"; then
  ok "8o: ignores arbitrary MESSAGE even on an otherwise valid marker"
else
  bad "8o: raw marker MESSAGE leaked or displaced the cause"
fi
reset
jq -c '.JSM_STAGE = "list" | .JSM_CAUSE = "stage-failed" | .JSM_SKILLS = ""' "$TMP/markers" >"$TMP/list-marker"
TEST_INVOCATION="$failed_invocation" TEST_JOURNAL_FILE="$TMP/list-marker" \
  run jsm-auto-update.service >/dev/null 2>&1 || bad "8o: list-stage marker blocked the alert"
grep -q 'Checking for skill updates failed; no skill was updated' "$TMP/calls" \
  && ok "8o: a failed update check is named as one" \
  || bad "8o: list-stage failure lost its message"

reset
: >"$TMP/jargs"
TEST_JOURNAL_DELAY="$TMP/journal-ready" run_jsm_alert >/dev/null 2>&1 \
  || bad "8p: delayed marker alert failed"
if grep -q 'needs manual attention' "$TMP/calls" && [ "$(wc -l <"$TMP/jargs")" -eq 2 ]; then
  ok "8p: one bounded retry recovers a delayed journal marker"
else
  bad "8p: delayed marker was lost or retried without a bound"
fi
reset
TEST_JOURNAL_RC=124 run_jsm_alert >/dev/null 2>&1 || bad "8p: journal timeout blocked the page"
grep -q 'no validated failure summary' "$TMP/calls" && ok "8p: journal timeout still sends a generic failure" \
  || bad "8p: journal timeout lost the failure alert"
reset
rc=0
PATH="$TMP/bin:$PATH" UNIT_ALERT_TEST_MODE=1 UNIT_ALERT_STAMP_DIR="$TMP/stamps" \
  DISCORD_NOTIFY_BIN="$TMP/bin/notify-stub" TEST_CALLS="$TMP/calls" \
  TEST_INVOCATION="$failed_invocation" TEST_JOURNAL_HANG=1 UNIT_ALERT_JOURNAL_TIMEOUT=0.1 \
  timeout --kill-after=1 6 bash "$SCRIPT" jsm-auto-update.service >/dev/null 2>&1 || rc=$?
if [ "$rc" -eq 0 ] && grep -q 'no validated failure summary' "$TMP/calls"; then
  ok "8p: TERM-ignoring journal is killed within the bounded lookup and still pages"
else
  bad "8p: TERM-ignoring journal blocked the page (outer timeout exit $rc)"
fi

# JSM-specific diagnostics must not swallow a new backup/security incident.
reset
run_jsm_alert >/dev/null 2>&1 || bad "8q: initial JSM alert failed"
TEST_JOURNAL='backup refused: sensitive indicator found' run backup-harness.service >/dev/null 2>&1 \
  || bad "8q: backup security failure alert failed"
if [ "$(pages)" -eq 2 ] && grep -q 'backup refused: sensitive indicator found' "$TMP/calls"; then
  ok "8q: JSM alert cannot mute a backup security failure or its diagnostic"
else
  bad "8q: JSM changes muted backup/security failure"
fi

# 11. One page per failure streak, plus a reminder (#1339).
# Every case pages once for real (so the script writes its own stamp), then
# backdates that stamp past the cooldown and plants the manager records the
# streak rule reads: F = "Failed with result", S = a start job that finished
# with JOB_RESULT=done. Offsets are seconds relative to now.
now_s=$(date +%s)
streak_journal() {
  local spec kind t
  : >"$TMP/streak.jsonl"
  for spec in "$@"; do
    kind=${spec%%:*} t=$((now_s + ${spec#*:}))
    if [ "$kind" = S ]; then
      printf '{"USER_UNIT":"backup-harness.service","MESSAGE_ID":"39f53479d3a045ac8e11786248231fbf","JOB_RESULT":"done","MESSAGE":"Finished","__REALTIME_TIMESTAMP":"%s000000"}\n' "$t"
    else
      printf '{"USER_UNIT":"backup-harness.service","MESSAGE_ID":"d9b373ed55a64feb8242e02dbe79a49c","MESSAGE":"Failed","__REALTIME_TIMESTAMP":"%s000000"}\n' "$t"
    fi >>"$TMP/streak.jsonl"
  done
  # The failing run's own output, for the tail read (default invocation id).
  printf '{"_SYSTEMD_INVOCATION_ID":"f9b7ae2557204e71900a7d4d69f7784d","MESSAGE":"memory push refused","__REALTIME_TIMESTAMP":"%s000000"}\n' "$now_s" >>"$TMP/streak.jsonl"
}
# streak_case <seconds since the last page> <records...>: pages once, backdates
# the stamp, plants the records, runs the second failure; stderr in $TMP/serr.
streak_case() {
  local age=$1; shift
  reset
  run backup-harness.service >/dev/null 2>&1
  plant_stamps "$((now_s - age))" || bad "11: no stamp was created to backdate"
  streak_journal "$@"
  ( export TEST_JOURNAL_FILE="$TMP/streak.jsonl"; run backup-harness.service >/dev/null 2>"$TMP/serr" ) || true
}

# 11a. still failing, nothing succeeded since the page 2 h ago: no second page.
# The success 3 h ago is BEFORE the page, so it must not start a new streak.
streak_case 7200 S:-10800 F:-60
[ "$(pages)" -eq 1 ] && ok "11a: a failure inside its streak does not page again" \
  || bad "11a: an unchanged failure streak paged again (pages: $(pages))"
grep -q 'suppressed: backup-harness.service has failed 1 time(s) with no successful run' "$TMP/serr" \
  && ok "11a: the suppression is logged with the failure count" \
  || bad "11a: suppression not explained: $(cat "$TMP/serr")"

# 11b. PLANTED NEGATIVE: a success since the page starts a new streak, which pages.
streak_case 7200 S:-600 F:-60
[ "$(pages)" -eq 2 ] && ok "11b: a failure after a success pages as a new streak" \
  || bad "11b: a new failure streak was suppressed (pages: $(pages))"

# 11c. past the reminder interval the streak pages again, and says so.
streak_case 73000 F:-40000 F:-60
[ "$(pages)" -eq 2 ] && ok "11c: a streak older than UNIT_ALERT_REPEAT pages a reminder" \
  || bad "11c: no reminder after the repeat interval (pages: $(pages))"
sed -n '/^ARGS:/{n;n;p}' "$TMP/calls" | tail -1 | grep -q '^Still failing: 2 failed run(s) and no successful run since the last alert at ' \
  && ok "11c: the reminder's second line says it is still failing, with the count" \
  || bad "11c: reminder body wrong: $(tail -n +2 "$TMP/calls" | head -20)"

# 11d. PLANTED NEGATIVE: an unreadable journal never suppresses.
reset
run backup-harness.service >/dev/null 2>&1
plant_stamps "$((now_s - 7200))" || bad "11d: no stamp"
streak_journal F:-60
( export TEST_JOURNAL_FILE="$TMP/streak.jsonl" TEST_JOURNAL_RC=1; run backup-harness.service >/dev/null 2>"$TMP/serr" ) || true
[ "$(pages)" -eq 2 ] && ok "11d: a journal read failure pages" || bad "11d: a failed journal read suppressed the page"
grep -q 'cannot tell from the journal' "$TMP/serr" && ok "11d: the unreadable journal is named" \
  || bad "11d: no diagnostic for the unreadable journal: $(cat "$TMP/serr")"

# 11e. PLANTED NEGATIVE: a journal that does not show THIS failure is not
# trusted to prove "no success since" either (journald may be behind, or the
# disk full): the only failure record predates the page, so it pages.
: >"$TMP/jargs"
( export TEST_JARGS="$TMP/jargs"; streak_case 7200 F:-9000 )
[ "$(pages)" -eq 2 ] && ok "11e: a journal missing the current failure pages" \
  || bad "11e: suppressed on a journal that could not see the failure (pages: $(pages))"
# The streak reads are the ones with --since. A read that worked but did not
# show the failure is retried once, never more (the 60 s unit budget).
[ "$(grep -c -e '--since' "$TMP/jargs")" -eq 2 ] && ok "11e: a read without the failure is retried exactly once" \
  || bad "11e: streak reads were not 2: $(grep -c -e '--since' "$TMP/jargs")"

# 11f. a hung journal is bounded, pages, and is read only once: the unit's
# TimeoutStartSec is 60 s, and three hung reads plus the tail read and the
# send's 15 s would not fit in it.
reset
run backup-harness.service >/dev/null 2>&1
plant_stamps "$((now_s - 7200))" || bad "11f: no stamp"
: >"$TMP/jargs"
( export TEST_JOURNAL_HANG=1 UNIT_ALERT_JOURNAL_TIMEOUT=1 UNIT_ALERT_JOURNAL_LINES=1 TEST_JARGS="$TMP/jargs"; run backup-harness.service >/dev/null 2>&1 ) || true
[ "$(pages)" -eq 2 ] && ok "11f: a hung journal does not suppress the page" || bad "11f: a hung journal suppressed the page"
[ "$(grep -c -e '--since' "$TMP/jargs")" -eq 1 ] && ok "11f: a hung streak read is not retried" \
  || bad "11f: a hung journal was read $(grep -c -e '--since' "$TMP/jargs") times by the streak rule"

# 11k. a read whose output is not the journal's JSON pages without a retry.
reset
run backup-harness.service >/dev/null 2>&1
plant_stamps "$((now_s - 7200))" || bad "11k: no stamp"
: >"$TMP/jargs"
( export TEST_JARGS="$TMP/jargs"; run backup-harness.service >/dev/null 2>"$TMP/serr" ) || true
[ "$(pages)" -eq 2 ] && grep -q 'cannot tell from the journal' "$TMP/serr" \
  && ok "11k: unparseable journal output pages and says why" \
  || bad "11k: unparseable journal output suppressed or went unexplained: $(cat "$TMP/serr")"
[ "$(grep -c -e '--since' "$TMP/jargs")" -eq 1 ] && ok "11k: unparseable output is not retried" \
  || bad "11k: unparseable output was read $(grep -c -e '--since' "$TMP/jargs") times"

# 11g. UNIT_ALERT_REPEAT=0 turns the rule off: the cooldown alone decides.
reset
run backup-harness.service >/dev/null 2>&1
plant_stamps "$((now_s - 7200))" || bad "11g: no stamp"
streak_journal F:-60
( export TEST_JOURNAL_FILE="$TMP/streak.jsonl" UNIT_ALERT_REPEAT=0; run backup-harness.service >/dev/null 2>&1 ) || true
[ "$(pages)" -eq 2 ] && ok "11g: UNIT_ALERT_REPEAT=0 pages every failure past the cooldown" \
  || bad "11g: UNIT_ALERT_REPEAT=0 still suppressed"

# 11h. an unusable value is named and falls back to the default, so it suppresses.
reset
run backup-harness.service >/dev/null 2>&1
plant_stamps "$((now_s - 7200))" || bad "11h: no stamp"
streak_journal F:-60
( export TEST_JOURNAL_FILE="$TMP/streak.jsonl" UNIT_ALERT_REPEAT=20h; run backup-harness.service >/dev/null 2>"$TMP/serr" ) || true
grep -q "ignoring unusable UNIT_ALERT_REPEAT='20h'" "$TMP/serr" && ok "11h: unusable UNIT_ALERT_REPEAT is named on stderr" \
  || bad "11h: bad UNIT_ALERT_REPEAT swallowed: $(cat "$TMP/serr")"
[ "$(pages)" -eq 1 ] && ok "11h: the default interval applies instead" || bad "11h: fallback did not apply (pages: $(pages))"

# 11i. the privacy policy keeps the streak rule out of the journal entirely.
reset
run backup-harness.service >/dev/null 2>&1
plant_stamps "$((now_s - 7200))" || bad "11i: no stamp"
: >"$TMP/jargs"
( export UNIT_ALERT_JOURNAL_LINES=0 TEST_JARGS="$TMP/jargs"; run backup-harness.service >/dev/null 2>&1 ) || true
[ ! -s "$TMP/jargs" ] && ok "11i: zero-line privacy policy makes no streak journal call" \
  || bad "11i: privacy unit's streak check read the journal: $(cat "$TMP/jargs")"
[ "$(pages)" -eq 2 ] && ok "11i: a privacy unit keeps the cooldown-only behaviour" || bad "11i: privacy unit was suppressed"

# 11j. the cooldown still wins inside its window, before any journal read.
reset
run backup-harness.service >/dev/null 2>&1
: >"$TMP/jargs"
( export TEST_JARGS="$TMP/jargs"; run backup-harness.service >/dev/null 2>&1 ) || true
[ "$(pages)" -eq 1 ] && [ ! -s "$TMP/jargs" ] && ok "11j: inside the cooldown nothing reads the journal" \
  || bad "11j: cooldown path read the journal or paged (pages: $(pages)): $(cat "$TMP/jargs")"

# ── 9. wiring: the units that must page, and the template that pages ─────────
for u in backup-harness codex-auto-update dcg-auto-update docker-hygiene mcp-servers-update pkg-cache-prune reclaim-sweep session-archive session-search skills-update telemetry-archive tools-auto-update wt-sweep; do
  grep -qx 'OnFailure=harness-unit-failure-alert@%n.service' "systemd/$u.service" \
    && ok "9: $u.service is wired to the alert template" \
    || bad "9: $u.service has no OnFailure= handler"
done
grep -qx 'ExecStart=%h/.claude/scripts/unit-failure-alert.sh %i' systemd/harness-unit-failure-alert@.service \
  && ok "9: template ExecStart passes the instance name" || bad "9: template ExecStart shape changed"
# jq lives only in ~/.local/bin; without it on the unit PATH discord-notify.sh
# cannot build its payload and every page is a silent no-op.
grep -qx 'Environment=PATH=/usr/bin:/bin' systemd/harness-unit-failure-alert@.service \
  && ok "9: template PATH is root-owned system helpers only" \
  || bad "9: template PATH permits user-writable helper shadowing"
# Units are COPIED by explicit name in sync.sh; an unregistered unit never deploys.
grep -q 'harness-unit-failure-alert@.service' sync.sh \
  && ok "9: template is registered in sync.sh UNITS" || bad "9: template missing from sync.sh UNITS — it would never install"

# ── 10. systemd accepts the units ───────────────────────────────────────────
# ExecStart is rewritten to /bin/true on portable copies because systemd-analyze
# resolves executables on the CURRENT host and CI has no /home/user layout.
# Unit/OnFailure/template semantics are unchanged by that substitution.
for u in harness-unit-failure-alert@.service $(printf '%s.service ' backup-harness codex-auto-update dcg-auto-update docker-hygiene mcp-servers-update pkg-cache-prune reclaim-sweep session-archive session-search skills-update telemetry-archive tools-auto-update wt-sweep); do
  cp "systemd/$u" "$TMP/$u"
  # Collapse multi-line ExecStart before replacing it, or continuation lines are
  # parsed as stray directives after the first-line rewrite.
  sed -i ':a; /\\$/ { N; s/\\\n[[:space:]]*/ /; ba; }' "$TMP/$u"
  sed -i -e 's|^ExecStart=.*|ExecStart=/bin/true|' \
         -e 's|^ExecCondition=.*|ExecCondition=/bin/true|' \
         -e 's|^ConditionFileIsExecutable=.*|ConditionFileIsExecutable=/bin/true|' "$TMP/$u"
done
verify_args=("$TMP/harness-unit-failure-alert@.service")
for u in backup-harness codex-auto-update dcg-auto-update docker-hygiene mcp-servers-update pkg-cache-prune reclaim-sweep session-archive session-search skills-update telemetry-archive tools-auto-update wt-sweep; do verify_args+=("$TMP/$u.service"); done
if systemd-analyze verify "${verify_args[@]}" 2>"$TMP/verify.err"; then
  ok "10: systemd-analyze verify accepts the template and all thirteen wired units"
else
  bad "10: systemd-analyze verify rejected a unit: $(cat "$TMP/verify.err")"
fi

echo "unit-failure-alert: $pass passed, $fail failed"
[ "$fail" -eq 0 ]
