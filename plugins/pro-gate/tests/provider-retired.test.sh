#!/usr/bin/env bash
# #1490: the ChatGPT provider and the @steipete/oracle package are retired; pro-gate is Gemini-only.
# Pins the retirement contract: a box still configured for another provider is refused with a
# message naming the removal (engine exit 2 before any state, doctor exit 1, daemon parked rather
# than exiting into a restart loop), a ChatGPT conversation URL is no longer a valid conversation,
# and a conversation memo a ChatGPT-era run left behind is ignored and left in place, never revoked.
set -uo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
TDIR="$(mktemp -d "${TMPDIR:-/tmp}/pro-gate-provider-retired.XXXXXX")" || exit 1
DPID=""
cleanup() {
  [ -n "$DPID" ] && kill "$DPID" 2>/dev/null
  rm -rf "$TDIR"
}
trap cleanup EXIT
FAILS=0
pass() { printf 'ok - %s\n' "$1"; }
fail() { printf 'not ok - %s\n' "$1" >&2; [ -n "${2:-}" ] && printf '#   %s\n' "$2" >&2; FAILS=$((FAILS + 1)); }
check() { local name="$1"; shift; if "$@"; then pass "$name"; else fail "$name"; fi; }
not() { ! "$@"; }
RETIRED='is no longer supported: the ChatGPT provider and the @steipete/oracle package were retired'

# --- engine -------------------------------------------------------------------------------------
EHOME="$TDIR/engine-home"; mkdir -p "$EHOME" "$TDIR/repo" "$TDIR/stub-bin"
git -C "$TDIR/repo" init -q
# No test here may reach GitHub: gh is a stub that fails, and every engine call is time-bounded.
printf '#!/bin/sh\necho "stub gh: offline" >&2\nexit 1\n' > "$TDIR/stub-bin/gh"; chmod +x "$TDIR/stub-bin/gh"
run_engine() { # provider, then engine args
  local provider="$1"; shift
  env -u PRO_GATE_PROVIDER ${provider:+PRO_GATE_PROVIDER="$provider"} HOME="$TDIR" PRO_GATE_HOME="$EHOME" \
    PATH="$TDIR/stub-bin:$PATH" PRO_GATE_GH_BIN="$TDIR/stub-bin/gh" \
    PRO_GATE_BROWSER_MODE=native PRO_GATE_ORACLE_BIN="$TDIR/no-such-submit-cli" \
    timeout 60 bash "$ROOT/bin/oracle-review.sh" "$@"
}
run_engine chatgpt --pr https://github.com/acme/widgets/pull/1 --repo "$TDIR/repo" >"$TDIR/e-chatgpt.out" 2>"$TDIR/e-chatgpt.err"; rc=$?
check 'engine refuses PRO_GATE_PROVIDER=chatgpt with exit 2' test "$rc" -eq 2
check 'engine refusal names the retirement and #1490' grep -q -F "PRO_GATE_PROVIDER=chatgpt $RETIRED in pro-gate 0.68.0 (#1490)" "$TDIR/e-chatgpt.err"
check 'engine refusal creates no ledger, reservation or lock state' test -z "$(find "$EHOME" -mindepth 1 -print -quit)"
run_engine openai --pr https://github.com/acme/widgets/pull/1 --repo "$TDIR/repo" >/dev/null 2>"$TDIR/e-other.err"; rc=$?
check 'engine refuses any non-gemini provider, not only chatgpt' test "$rc" -eq 2
check 'engine refusal for another value quotes that value' grep -q -F "PRO_GATE_PROVIDER=openai $RETIRED" "$TDIR/e-other.err"
run_engine chatgpt --status >"$TDIR/e-status.out" 2>"$TDIR/e-status.err"
check 'read-only --status still answers under a retired provider' bash -c '! grep -q -F "no longer supported" "$1" "$2"' _ "$TDIR/e-status.out" "$TDIR/e-status.err"
for accepted in gemini GEMINI ''; do
  run_engine "$accepted" --pr https://github.com/acme/widgets/pull/1 --repo "$TDIR/repo" >/dev/null 2>"$TDIR/e-accepted.err"
  check "engine accepts PRO_GATE_PROVIDER='${accepted}' past the provider check" bash -c '! grep -q -F "no longer supported" "$1"' _ "$TDIR/e-accepted.err"
done

# --- doctor -------------------------------------------------------------------------------------
DHOME="$TDIR/doctor-home"; mkdir -p "$DHOME"
env HOME="$TDIR" PRO_GATE_HOME="$DHOME" PRO_GATE_PROVIDER=chatgpt bash "$ROOT/bin/pro-gate-doctor.sh" >"$TDIR/d.out" 2>"$TDIR/d.err"; rc=$?
check 'doctor fails under PRO_GATE_PROVIDER=chatgpt' test "$rc" -eq 1
check 'doctor names the retirement' grep -q -F "PRO_GATE_PROVIDER=chatgpt $RETIRED" "$TDIR/d.err"

# --- conversation URL shape ---------------------------------------------------------------------
url_ok() { bash -c '. "$1"; pg_conversation_url_ok "$2"' _ "$ROOT/lib/pro-gate-lib.sh" "$1"; }
check 'a Gemini conversation URL is a conversation' url_ok 'https://gemini.google.com/app/2f1c0d9e8b7a6f50'
check 'a Gemini /u/N conversation URL is a conversation' url_ok 'https://gemini.google.com/u/1/app/2f1c0d9e8b7a6f50'
check 'a ChatGPT conversation URL is no longer a conversation' not url_ok 'https://chatgpt.com/c/6a1b2c3d-0000-4000-8000-000000000001'

# --- stored rejected-capture records ------------------------------------------------------------
# A record written before #1490 names a chatgpt.com conversation. It must still validate, or the
# typed rejected-capture stop for its marker silently disappears; new records stay Gemini-only.
RHOME="$TDIR/rejected-home"; mkdir -p "$RHOME"
printf 'P0: none\n\nVERDICT: SHIP\n' > "$TDIR/rejected-capture.md"
rejected() { # mode url
  env PRO_GATE_HOME="$RHOME" bash -c '
    . "$1"; mode="$2" url="$3" capture="$4"
    marker="pg-run-acme-widgets-7-1797400000-4242"
    binding="{\"charged_spend_epoch\":1797400000,\"input_digest\":\"x\"}"
    if [ "$mode" = write ]; then
      pg_rejected_capture_write "$marker" template-verdict "$capture" "$url" "$binding"
      exit
    fi
    record="$(jq -cnS --arg url "$url" --arg ib "$(pg_review_sha256_text "$binding")" \
      --arg digest "$(pg_sha256 "$capture")" --rawfile capture "$capture" --arg marker "$marker" \
      "{capture:\$capture,capture_sha256:\$digest,charged_spend_epoch:1797400000,conversation_url:\$url,
        input_binding_digest:\$ib,marker:\$marker,record_type:\"rejected-capture/v1\",record_version:1,
        rejection:\"template-verdict\"}")"
    pg_rejected_capture_validate "$record" "$marker" "$binding"
  ' _ "$ROOT/lib/pro-gate-lib.sh" "$1" "$2" "$TDIR/rejected-capture.md"
}
CHATGPT_URL='https://chatgpt.com/c/6a1b2c3d-0000-4000-8000-000000000001'
GEMINI_URL='https://gemini.google.com/app/2f1c0d9e8b7a6f50'
check 'a stored ChatGPT-era rejected-capture record still validates' rejected validate "$CHATGPT_URL"
check 'control: a stored Gemini rejected-capture record validates' rejected validate "$GEMINI_URL"
check 'control: a record with some other URL does not validate' not rejected validate 'https://example.com/c/abc'
check 'a new rejected-capture record naming a ChatGPT URL is refused' not rejected write "$CHATGPT_URL"
check 'the refused ChatGPT write leaves no record' test -z "$(find "$RHOME" -mindepth 1 -print -quit)"
check 'control: a new Gemini rejected-capture record is written' rejected write "$GEMINI_URL"

# --- salvage: legacy ChatGPT memo ---------------------------------------------------------------
SHOME="$TDIR/salvage-home"; MEMO_DIR="$SHOME/conversation-urls"; mkdir -p "$MEMO_DIR"
LEGACY_URL='https://chatgpt.com/c/6a1b2c3d-0000-4000-8000-000000000001'
printf '%s\n' "$LEGACY_URL" > "$MEMO_DIR/pg-run-legacy-1"
# Control: a Gemini-shaped placeholder memo still takes the revoke path, so the probe below does
# reach memo recall and a missing revocation on the legacy memo is meaningful.
printf '%s\n' 'https://gemini.google.com/app/WEB:placeholder' > "$MEMO_DIR/pg-run-placeholder-1"
probe() { env HOME="$TDIR" PRO_GATE_HOME="$SHOME" NODE_OPTIONS= node "$ROOT/bin/cdp-salvage.mjs" --probe "$1" 1 1; }
probe pg-run-placeholder-1 >/dev/null 2>"$TDIR/s-control.err"
check 'control: a placeholder Gemini memo is still revoked on read' grep -q -F 'memo-revoked: the remembered conversation for "pg-run-placeholder-1" is not a conversation id' "$TDIR/s-control.err"
probe pg-run-legacy-1 >/dev/null 2>"$TDIR/s-legacy.err"
check 'a ChatGPT-era memo is not revoked' bash -c '! grep -q -F "memo-revoked" "$1"' _ "$TDIR/s-legacy.err"
check 'a ChatGPT-era memo keeps its bytes in place' test "$(cat "$MEMO_DIR/pg-run-legacy-1")" = "$LEGACY_URL"
check 'a ChatGPT-era memo leaves no claim or rejection record beside it' \
  test -z "$(find "$MEMO_DIR" -mindepth 1 -name 'pg-run-legacy-1?*' -print -quit)"
check 'a ChatGPT-era memo is not blacklisted' bash -c '! grep -r -q -F "$1" "$2" --exclude=pg-run-legacy-1' _ "$LEGACY_URL" "$SHOME"

# --- daemon: parks instead of exiting -----------------------------------------------------------
DH="$TDIR/daemon"
mkdir -p "$DH/.local/bin" "$DH/logs" "$DH/.config/pro-gate"
cp "$ROOT/daemon/daemon.sh" "$ROOT/daemon/run-daemon.sh" "$DH/"
cp "$ROOT/lib/pro-gate-lib.sh" "$DH/lib.sh"
chmod +x "$DH/daemon.sh" "$DH/run-daemon.sh"
RUNTIME_VERSION="$(tr -d '[:space:]' < "$ROOT/VERSION")"
printf '%s\n' "$RUNTIME_VERSION" > "$DH/VERSION"
printf '%s\n' "$RUNTIME_VERSION" > "$DH/EXPECTED_VERSION"
cp "$ROOT/skills/pro-gate/review-decision-v1.json" "$DH/review-decision-v1.json"
printf '1\n' > "$DH/.config/pro-gate/dangerous-mode-consent"
printf '#!/bin/sh\nexit 0\n' > "$DH/.local/bin/gh"; chmod +x "$DH/.local/bin/gh"
printf 'PRO_GATE_PROVIDER=chatgpt\n' > "$DH/.env"
DLOG="$DH/daemon.log"
env -u PRO_GATE_PROVIDER HOME="$DH" PRO_GATE_HOME="$DH" PRO_GATE_CONSENT_HOME="$DH/.config/pro-gate" \
  PRO_REVIEW_OWNERS=fakeowner PRO_REVIEW_POLL_SECONDS=1 PRO_GATE_BROWSER_MODE=native PATH="/usr/bin:/bin" \
  PRO_GATE_PROVIDER_RECHECK_SECS=1 bash "$DH/run-daemon.sh" >"$DLOG" 2>&1 &
DPID=$!
for _ in $(seq 1 50); do grep -q 'FATAL: PRO_GATE_PROVIDER=' "$DLOG" 2>/dev/null && break; sleep 0.2; done
check 'daemon logs the retirement for a .env that still says chatgpt' grep -q -F 'FATAL: PRO_GATE_PROVIDER=chatgpt is no longer supported' "$DLOG"
sleep 1
check 'daemon parks (stays alive) instead of exiting into a restart loop' kill -0 "$DPID"
check 'daemon never starts polling while parked' bash -c '! grep -q "pro-review-daemon starting" "$1"' _ "$DLOG"
# Deleting the .env line un-parks it at the next re-read.
printf '\n' > "$DH/.env"
for _ in $(seq 1 40); do grep -q 'PRO_GATE_PROVIDER accepted' "$DLOG" 2>/dev/null && break; sleep 0.25; done
check 'daemon resumes once the .env line is gone' grep -q -F 'PRO_GATE_PROVIDER accepted (gemini)' "$DLOG"
kill "$DPID" 2>/dev/null; wait "$DPID" 2>/dev/null; DPID=""

# A value the daemon's own service environment sets is not dropped by the re-read: it stays parked
# until the service changes (which needs a restart), and its message says where the value lives.
DLOG2="$DH/daemon-unit.log"
env PRO_GATE_PROVIDER=chatgpt HOME="$DH" PRO_GATE_HOME="$DH" PRO_GATE_CONSENT_HOME="$DH/.config/pro-gate" \
  PRO_REVIEW_OWNERS=fakeowner PRO_REVIEW_POLL_SECONDS=1 PRO_GATE_BROWSER_MODE=native PATH="/usr/bin:/bin" \
  PRO_GATE_PROVIDER_RECHECK_SECS=1 bash "$DH/run-daemon.sh" >"$DLOG2" 2>&1 &
DPID=$!
for _ in $(seq 1 50); do grep -q 'FATAL: PRO_GATE_PROVIDER=' "$DLOG2" 2>/dev/null && break; sleep 0.2; done
check 'daemon names the service environment for a service-set provider' grep -q -F "Remove it from the daemon's service environment" "$DLOG2"
sleep 3
check 'daemon stays parked across re-reads while its service sets chatgpt' bash -c '! grep -q "PRO_GATE_PROVIDER accepted" "$1"' _ "$DLOG2"
check 'the parked daemon is still alive' kill -0 "$DPID"
kill "$DPID" 2>/dev/null; wait "$DPID" 2>/dev/null; DPID=""

# A self-reload execs in place with .env's lines already exported. That value must still count as
# .env's, so deleting the line un-parks the reloaded daemon (the upgrade path: a running 0.67 daemon
# reloads into this one carrying PRO_GATE_PROVIDER=chatgpt from .env).
printf 'PRO_GATE_PROVIDER=chatgpt\n' > "$DH/.env"
rm -f "$DH/.deploy-stamp"
DLOG3="$DH/daemon-reload.log"
env -u PRO_GATE_PROVIDER HOME="$DH" PRO_GATE_HOME="$DH" PRO_GATE_CONSENT_HOME="$DH/.config/pro-gate" \
  PRO_REVIEW_OWNERS=fakeowner PRO_REVIEW_POLL_SECONDS=1 PRO_GATE_BROWSER_MODE=native PATH="/usr/bin:/bin" \
  PRO_GATE_PROVIDER_RECHECK_SECS=1 bash "$DH/run-daemon.sh" >"$DLOG3" 2>&1 &
DPID=$!
for _ in $(seq 1 50); do grep -q 'FATAL: PRO_GATE_PROVIDER=' "$DLOG3" 2>/dev/null && break; sleep 0.2; done
printf 'reload-1\n' > "$DH/.deploy-stamp"
for _ in $(seq 1 50); do [ "$(grep -c 'FATAL: PRO_GATE_PROVIDER=' "$DLOG3" 2>/dev/null)" -ge 2 ] && break; sleep 0.2; done
check 'a parked daemon reloads in place on a new deploy' grep -q -F 'reloading in place' "$DLOG3"
check 'after the reload the park still names .env, not the service environment' \
  bash -c '[ "$(grep -c -F "Remove the line from" "$1")" -ge 2 ] && ! grep -q -F "service environment" "$1"' _ "$DLOG3"
printf '\n' > "$DH/.env"
for _ in $(seq 1 40); do grep -q 'PRO_GATE_PROVIDER accepted' "$DLOG3" 2>/dev/null && break; sleep 0.25; done
check 'the reloaded daemon resumes once the .env line is gone' grep -q -F 'PRO_GATE_PROVIDER accepted (gemini)' "$DLOG3"
kill "$DPID" 2>/dev/null; wait "$DPID" 2>/dev/null; DPID=""
rm -f "$DH/.deploy-stamp"

# The same inherited shape started fresh (no reload in this process): a value equal to .env's is .env's.
printf 'PRO_GATE_PROVIDER=chatgpt\n' > "$DH/.env"
DLOG4="$DH/daemon-inherited.log"
env PRO_GATE_PROVIDER=chatgpt HOME="$DH" PRO_GATE_HOME="$DH" PRO_GATE_CONSENT_HOME="$DH/.config/pro-gate" \
  PRO_REVIEW_OWNERS=fakeowner PRO_REVIEW_POLL_SECONDS=1 PRO_GATE_BROWSER_MODE=native PATH="/usr/bin:/bin" \
  PRO_GATE_PROVIDER_RECHECK_SECS=1 bash "$DH/run-daemon.sh" >"$DLOG4" 2>&1 &
DPID=$!
for _ in $(seq 1 50); do grep -q 'FATAL: PRO_GATE_PROVIDER=' "$DLOG4" 2>/dev/null && break; sleep 0.2; done
check 'an environment value equal to .env is named as .env' grep -q -F 'Remove the line from' "$DLOG4"
printf '\n' > "$DH/.env"
for _ in $(seq 1 40); do grep -q 'PRO_GATE_PROVIDER accepted' "$DLOG4" 2>/dev/null && break; sleep 0.25; done
check 'and deleting the .env line un-parks it' grep -q -F 'PRO_GATE_PROVIDER accepted (gemini)' "$DLOG4"
kill "$DPID" 2>/dev/null; wait "$DPID" 2>/dev/null; DPID=""

if [ "$FAILS" -ne 0 ]; then
  echo "provider-retired: $FAILS failure(s)" >&2
  exit 1
fi
echo 'provider-retired: ALL PASS'
