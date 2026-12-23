#!/usr/bin/env bash
# Hermetic tests for issue #583: a run cut short by Claude Code's
# background-task ceiling must not report success, and a run that delivers no
# commits must say so on every surface — the empty-delivery backstop that
# catches the NEXT unknown kill path without enumerating it.
#
# The incident (run issue-279-1787912111, better-ccflare#279, 2026-08-28):
# the SDK terminated the run with "Background tasks still running after 600s;
# terminating", claude exited 0, zero commits existed on the branch, and the
# wrapper printed "done. Review the work" over an empty PR with a clean
# run record. Nothing anywhere said the run was cut off. There is no
# structured signal for this kill the wrapper can reach (neither observed
# kill left ANY transcript record), so the tee'd log string is the seam.
#
# Stub layout mirrors claude-loop-budget-stop.test.sh: PATH-stubbed curl
# (health probe + Discord posts) and claude; C4 alone lets the run open its
# draft PR, against a stubbed gh.
#
# Planted negatives (contract-required, issue #583 — both false-pass against
# the pre-#583 wrapper; run issue-279-1787912111 did exactly this):
#   C1 — a stubbed run whose output contains the ceiling line and which makes
#        no commits must NOT print "done. Review the work" and must NOT exit 0.
#   C2 — a stubbed CLEAN run that simply commits nothing must trip the
#        empty-delivery check ("no commits produced" on every surface) while
#        still exiting 0.
set -uo pipefail

HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)  # repo root
LOOP="$HERE/bin/claude-loop.sh"
TMP=$(mktemp -d) || exit 1
trap 'rm -rf "$TMP"' EXIT
export HOME="$TMP/home"; mkdir -p "$HOME"

pass=0 fail=0
ok()  { pass=$((pass+1)); }
bad() { fail=$((fail+1)); echo "FAIL: $*" >&2; }

bash -n "$LOOP" || { echo "FAIL: $LOOP does not parse" >&2; exit 1; }

mkdir -p "$TMP/bin"
cat >"$TMP/bin/curl" <<'STUB'
#!/usr/bin/env bash
printf '%s\n' "$*" >> "${CURL_CALLS:?}"
prev=""
for a in "$@"; do
  [ "$prev" = "-d" ] && printf '%s' "$a" > "${CURL_PAYLOAD:?}"
  prev="$a"
done
exit 0
STUB
chmod +x "$TMP/bin/curl"

cat >"$TMP/bin/claude" <<'STUB'
#!/usr/bin/env bash
printf '%s\n' "$*" >> "${CLAUDE_CALLS:?}"
# Record the ceiling env the wrapper handed us (issue #583 scope item 5): the
# raised default must actually reach claude's environment.
if [ -n "${CEILING_CHECK_FILE:-}" ]; then
  printf '%s' "${CLAUDE_CODE_PRINT_BG_WAIT_CEILING_MS:-UNSET}" > "$CEILING_CHECK_FILE"
fi
# Simulate delivered work: a committing run moves HEAD past the start commit
# (cwd is the worktree — claude-loop cd's there before launching claude).
if [ "${CLAUDE_STUB_COMMIT:-0}" = 1 ]; then
  git -c user.email=t@t -c user.name=t commit -q --allow-empty -m "stub work"
fi
if [ "${CLAUDE_STUB_DIRTY:-0}" -gt 0 ] 2>/dev/null; then
  i=1
  while [ "$i" -le "$CLAUDE_STUB_DIRTY" ]; do
    printf 'stranded work %s\n' "$i" > "stranded-$i.txt"
    i=$((i+1))
  done
fi
# A damaged index makes `git status` fail while HEAD and the push still work.
if [ "${CLAUDE_STUB_BREAK_INDEX:-0}" = 1 ]; then
  printf 'damaged' > "$(git rev-parse --git-path index)"
fi
# A run that merely TALKS ABOUT the ceiling message mid-line (a run working
# on the wrapper itself, say) must not read as killed — the wrapper's grep
# is anchored to line start.
if [ "${CLAUDE_STUB_MENTION:-0}" = 1 ]; then
  echo "investigating the 'Background tasks still running after' kill path"
  echo "Background tasks still running after a hook stop is a different beast"
fi
echo "stub claude ran"
# Simulate the SDK's background-task ceiling termination: the message is the
# CLI's own line on the merged output stream, and the process then exits 0
# (verified on run issue-279-1787912111 — that exit 0 is the entire trap
# this suite exists to guard against).
if [ "${CLAUDE_STUB_BG_KILL:-0}" = 1 ]; then
  echo "Background tasks still running after 600s; terminating. Set CLAUDE_CODE_PRINT_BG_WAIT_CEILING_MS=0 to wait indefinitely."
fi
exit "${CLAUDE_STUB_RC:-0}"
STUB
chmod +x "$TMP/bin/claude"

printf '#!/usr/bin/env bash\nexit 0\n' >"$TMP/bin/gh"
chmod +x "$TMP/bin/gh"

export PATH="$TMP/bin:$PATH"
export CURL_CALLS="$TMP/curl-calls.log" CURL_PAYLOAD="$TMP/payload.json"
export CLAUDE_CALLS="$TMP/claude-calls.log"
# Health probe: the curl stub exits 0 for every call, so `curl -sf .../health`
# passes and the run proceeds. Host string deliberately not "stub.invalid" so
# webhook-call greps can never count the health probe.
export ANTHROPIC_BASE_URL="https://ccflare.invalid"

git_q() { git -c user.email=t@t -c user.name=t -C "$1" "${@:2}"; }
mk_repo_with_origin() { # name -> prints "repo_path bare_path"
  local r=$TMP/$1 bare=$TMP/$1.git
  git init -q --bare "$bare"
  mkdir -p "$r"; git -C "$r" init -q -b main
  printf 'x\n' >"$r/f"; git_q "$r" add f; git_q "$r" commit -qm seed
  git_q "$r" remote add origin "$bare"
  git_q "$r" push -q origin main
  printf '%s %s\n' "$r" "$bare"
}
# Where claude-loop puts the worktree for a branch it is given.
wt_of() { printf '%s/.claude/worktrees/%s\n' "$1" "$2"; }

echo "== C1 (PLANTED NEGATIVE): bg-ceiling kill + no commits must NOT look like success on ANY surface =="
read -r R1 _BARE1 <<<"$(mk_repo_with_origin cs-c1)"
WT1=$(wt_of "$R1" cut-c1)
: >"$CURL_CALLS"; : >"$CURL_PAYLOAD"; : >"$CLAUDE_CALLS"
OUTPUT=$(CLAUDE_STUB_BG_KILL=1 DISCORD_WEBHOOK_URL="https://stub.invalid/wh" \
  bash "$LOOP" "$R1" "test prompt" cut-c1 --no-pr 2>&1); RC=$?
[ "$RC" != 0 ] && ok || bad "C1 bg-ceiling-killed run exited 0 (the issue-279 lie)"
[ "$RC" = 96 ] && ok || bad "C1 exit $RC (want the distinct cut-short code 96)"
case "$OUTPUT" in
  *"done. Review the work"*) bad "C1 PLANTED NEGATIVE: bg-ceiling-killed run printed the clean-run done text:
$OUTPUT" ;;
  *) ok ;;
esac
case "$OUTPUT" in *"CUT-SHORT (background-tasks)"*) ok ;; *) bad "C1 output lacks CUT-SHORT (background-tasks): $OUTPUT" ;; esac
case "$OUTPUT" in *"no commits produced"*) ok ;; *) bad "C1 output lacks no-commits-produced: $OUTPUT" ;; esac
LOG1=$(printf '%s\n' "$OUTPUT" | sed -n 's/^==> log:[[:space:]]*//p')
{ [ -n "$LOG1" ] && grep -q "CUT-SHORT (background-tasks)" "$LOG1" 2>/dev/null; } && ok \
  || bad "C1 run log lacks the CUT-SHORT line: log=$LOG1"
{ [ -n "$LOG1" ] && grep -q "no commits produced" "$LOG1" 2>/dev/null; } && ok \
  || bad "C1 run log lacks the no-commits line: log=$LOG1"
CONTENT=$(jq -r .content "$CURL_PAYLOAD" 2>/dev/null)
grep -qF "CUT-SHORT (background-tasks)" <<<"$CONTENT" && ok || bad "C1 Discord payload lacks CUT-SHORT (background-tasks): $CONTENT"
grep -q "NOT done" <<<"$CONTENT" && ok || bad "C1 Discord payload does not say stopped-not-done: $CONTENT"
grep -q "no commits produced" <<<"$CONTENT" && ok || bad "C1 Discord payload lacks no-commits-produced: $CONTENT"
grep -q "finished OK" <<<"$CONTENT" && bad "C1 Discord payload claims finished OK: $CONTENT" || ok

echo "== C2 (PLANTED NEGATIVE): a clean run that commits nothing trips the empty-delivery backstop; exit stays 0 =="
read -r R2 _BARE2 <<<"$(mk_repo_with_origin cs-c2)"
WT2=$(wt_of "$R2" cut-c2)
: >"$CURL_CALLS"; : >"$CURL_PAYLOAD"; : >"$CLAUDE_CALLS"
OUTPUT=$(DISCORD_WEBHOOK_URL="https://stub.invalid/wh" \
  bash "$LOOP" "$R2" "test prompt" cut-c2 --no-pr 2>&1); RC=$?
[ "$RC" = 0 ] && ok || bad "C2 empty clean run exit $RC (want 0 — visibility, not failure)"
case "$OUTPUT" in
  *"==> done. Review the work, then merge or discard:"*) bad "C2 PLANTED NEGATIVE: empty run printed the clean done text:
$OUTPUT" ;;
  *) ok ;;
esac
case "$OUTPUT" in *"no commits produced"*) ok ;; *) bad "C2 output lacks no-commits-produced: $OUTPUT" ;; esac
case "$OUTPUT" in *"CUT-SHORT"*|*"BUDGET-STOPPED"*) bad "C2 empty-but-uncut run printed a cut-short surface: $OUTPUT" ;; *) ok ;; esac
LOG2=$(printf '%s\n' "$OUTPUT" | sed -n 's/^==> log:[[:space:]]*//p')
{ [ -n "$LOG2" ] && grep -q "no commits produced" "$LOG2" 2>/dev/null; } && ok \
  || bad "C2 run log lacks the no-commits line: log=$LOG2"
CONTENT=$(jq -r .content "$CURL_PAYLOAD" 2>/dev/null)
grep -q "finished OK" <<<"$CONTENT" && ok || bad "C2 Discord payload lacks finished OK (empty is visibility, not failure): $CONTENT"
grep -q "no commits produced" <<<"$CONTENT" && ok || bad "C2 Discord payload lacks no-commits-produced: $CONTENT"

echo "== C3 (control): a committing clean run's surfaces stay byte-identical; the raised bg ceiling reaches claude's env =="
read -r R3 _BARE3 <<<"$(mk_repo_with_origin cs-c3)"
WT3=$(wt_of "$R3" cut-c3)
: >"$CURL_CALLS"; : >"$CURL_PAYLOAD"; : >"$CLAUDE_CALLS"
OUTPUT=$(CLAUDE_STUB_COMMIT=1 CEILING_CHECK_FILE="$TMP/ceiling-c3" DISCORD_WEBHOOK_URL="https://stub.invalid/wh" \
  bash "$LOOP" "$R3" "test prompt" cut-c3 --no-pr 2>&1); RC=$?
[ "$RC" = 0 ] && ok || bad "C3 clean committing run exit $RC (want 0)"
case "$OUTPUT" in
  *"==> done. Review the work, then merge or discard:"*) ok ;;
  *) bad "C3 clean committing run lost its exact done line:
$OUTPUT" ;;
esac
case "$OUTPUT" in *"no commits produced"*|*"CUT-SHORT"*|*"BUDGET-STOPPED"*) bad "C3 clean committing run printed a warn surface: $OUTPUT" ;; *) ok ;; esac
CONTENT=$(jq -r .content "$CURL_PAYLOAD" 2>/dev/null)
[ ! -s "$CURL_PAYLOAD" ] && ok || bad "C3 routine completion must remain silent: $CONTENT"
LOG3=$(printf '%s\n' "$OUTPUT" | sed -n 's/^==> log:[[:space:]]*//p')
grep -q "finished OK" "$LOG3" && ok || bad "C3 routine completion must remain logged"
grep -q "no commits produced" <<<"$CONTENT" && bad "C3 Discord payload wrongly claims no commits: $CONTENT" || ok
# Scope item 5: with nothing pre-set, the wrapper aligns the SDK's bg-wait
# ceiling with the wall-clock fence default, not the stock 600s. The default
# is three hours since dotfiles#968 (was one hour); the pin follows the fence.
[ "$(cat "$TMP/ceiling-c3" 2>/dev/null)" = "10800000" ] && ok \
  || bad "C3 claude env CLAUDE_CODE_PRINT_BG_WAIT_CEILING_MS=$(cat "$TMP/ceiling-c3" 2>/dev/null) (want 10800000)"

echo "== C4: a bg-ceiling kill AFTER commits landed is cut-short (not empty), and the commits still reach the PR =="
read -r R4 BARE4 <<<"$(mk_repo_with_origin cs-c4)"
WT4=$(wt_of "$R4" cut-c4)
: >"$CURL_CALLS"; : >"$CURL_PAYLOAD"; : >"$CLAUDE_CALLS"
OUTPUT=$(GIT_AUTHOR_NAME=t GIT_AUTHOR_EMAIL=t@t GIT_COMMITTER_NAME=t GIT_COMMITTER_EMAIL=t@t \
  CLAUDE_STUB_BG_KILL=1 CLAUDE_STUB_COMMIT=1 DISCORD_WEBHOOK_URL="https://stub.invalid/wh" \
  bash "$LOOP" "$R4" "test prompt" cut-c4 2>&1); RC=$?
[ "$RC" = 96 ] && ok || bad "C4 exit $RC (want 96)"
case "$OUTPUT" in *"CUT-SHORT (background-tasks)"*) ok ;; *) bad "C4 output lacks CUT-SHORT: $OUTPUT" ;; esac
case "$OUTPUT" in *"no commits produced"*) bad "C4 committing run wrongly claimed no commits produced: $OUTPUT" ;; *) ok ;; esac
# The kill must not strand the delivered commits: the post-run push still ran.
WANT_SHA=$(git -C "$WT4" rev-parse HEAD)
GOT_SHA=$(git -C "$BARE4" rev-parse cut-c4 2>/dev/null)
{ [ -n "$WANT_SHA" ] && [ "$WANT_SHA" = "$GOT_SHA" ]; } && ok \
  || bad "C4 commits did not reach the origin branch (want $WANT_SHA got $GOT_SHA)"

echo "== C5: a pre-set CLAUDE_CODE_PRINT_BG_WAIT_CEILING_MS wins over the aligned default =="
read -r R5 _BARE5 <<<"$(mk_repo_with_origin cs-c5)"
WT5=$(wt_of "$R5" cut-c5)
: >"$CLAUDE_CALLS"
CLAUDE_CODE_PRINT_BG_WAIT_CEILING_MS=1234 CLAUDE_STUB_COMMIT=1 CEILING_CHECK_FILE="$TMP/ceiling-c5" \
  DISCORD_WEBHOOK_URL="https://stub.invalid/wh" \
  bash "$LOOP" "$R5" "test prompt" cut-c5 --no-pr >/dev/null 2>&1; RC=$?
[ "$RC" = 0 ] && ok || bad "C5 exit $RC"
[ "$(cat "$TMP/ceiling-c5" 2>/dev/null)" = "1234" ] && ok \
  || bad "C5 pre-set ceiling did not win: $(cat "$TMP/ceiling-c5" 2>/dev/null)"

echo "== C5b (inward vet): a pre-set ceiling of 0 (wait forever) is overridden to the wall-clock value =="
read -r R5B _BARE5B <<<"$(mk_repo_with_origin cs-c5b)"
WT5B=$(wt_of "$R5B" cut-c5b)
: >"$CLAUDE_CALLS"
CLAUDE_CODE_PRINT_BG_WAIT_CEILING_MS=0 CLAUDE_STUB_COMMIT=1 CEILING_CHECK_FILE="$TMP/ceiling-c5b" \
  DISCORD_WEBHOOK_URL="https://stub.invalid/wh" \
  bash "$LOOP" "$R5B" "test prompt" cut-c5b --no-pr >/dev/null 2>&1; RC=$?
[ "$RC" = 0 ] && ok || bad "C5b exit $RC"
[ "$(cat "$TMP/ceiling-c5b" 2>/dev/null)" = "10800000" ] && ok \
  || bad "C5b ceiling=0 (unfenced idle wait) was not overridden: $(cat "$TMP/ceiling-c5b" 2>/dev/null) (want 10800000)"

echo "== C6: a run that merely mentions the ceiling string is NOT read as killed (mid-line AND bare column-0 prefix) =="
read -r R6 _BARE6 <<<"$(mk_repo_with_origin cs-c6)"
WT6=$(wt_of "$R6" cut-c6)
: >"$CURL_CALLS"; : >"$CURL_PAYLOAD"; : >"$CLAUDE_CALLS"
OUTPUT=$(CLAUDE_STUB_MENTION=1 CLAUDE_STUB_COMMIT=1 DISCORD_WEBHOOK_URL="https://stub.invalid/wh" \
  bash "$LOOP" "$R6" "test prompt" cut-c6 --no-pr 2>&1); RC=$?
[ "$RC" = 0 ] && ok || bad "C6 exit $RC (a mid-line mention must not read as a kill)"
case "$OUTPUT" in *"CUT-SHORT"*) bad "C6 mid-line mention tripped the cut-short detector: $OUTPUT" ;; *) ok ;; esac

echo
echo '== A1728-unhandled-stop: committing worker terminated mid-task must still notify =='
read -r RA _BAREA <<<"$(mk_repo_with_origin cs-a1728)"
WTA=$(wt_of "$RA" cut-a1728)
: >"$CURL_CALLS"; : >"$CURL_PAYLOAD"
OUTPUT=$(CLAUDE_STUB_COMMIT=1 CLAUDE_STUB_BG_KILL=1 DISCORD_WEBHOOK_URL="https://stub.invalid/wh" \
  bash "$LOOP" "$RA" "test prompt" cut-a1728 --no-pr 2>&1); RC=$?
[ "$RC" = 96 ] && ok || bad "A1728 unhandled stop exit $RC"
CONTENT=$(jq -r .content "$CURL_PAYLOAD" 2>/dev/null)
grep -q 'NOT done' <<<"$CONTENT" && ok || bad 'A1728 unhandled stop must remain visible even after commits'

echo '== C8: a worktree whose state cannot be read is never reported clean or done =='
read -r R8 _BARE8 <<<"$(mk_repo_with_origin cs-c8)"
WT8=$(wt_of "$R8" cut-c8)
: >"$CURL_CALLS"; : >"$CURL_PAYLOAD"
OUTPUT=$(CLAUDE_STUB_COMMIT=1 CLAUDE_STUB_BREAK_INDEX=1 DISCORD_WEBHOOK_URL="https://stub.invalid/wh" \
  bash "$LOOP" "$R8" "test prompt" cut-c8 --no-pr 2>&1); RC=$?
[ "$RC" = 0 ] && ok || bad "C8 exit $RC (want the worker's own 0)"
case "$OUTPUT" in *"worktree state unknown"*) ok ;; *) bad "C8 output lacks the unknown state: $OUTPUT" ;; esac
case "$OUTPUT" in *"done. Review the work"*) bad "C8 reported a bare done: $OUTPUT" ;; *) ok ;; esac
CONTENT=$(jq -r .content "$CURL_PAYLOAD" 2>/dev/null)
grep -q 'worktree state unknown' <<<"$CONTENT" && ok || bad "C8 notice lacks the unknown state: $CONTENT"

echo "claude-loop-cut-short: $pass passed, $fail failed"
[ "$fail" = 0 ]
