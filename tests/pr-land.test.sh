#!/usr/bin/env bash
# pr-land.sh against a stubbed gh, git and wt-done. Every gh call is logged; the landing cases
# assert exactly one merge of the exact head, and every planted negative asserts no merge call
# at all. No network, no real GitHub.
set -uo pipefail
ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
SCRIPT_SRC="$ROOT/scripts/pr-land.sh"
TMP=$(mktemp -d /tmp/pr-land-test.XXXXXX) || exit 1
trap 'rm -rf "$TMP"' EXIT
pass=0 fail=0
ok() { pass=$((pass + 1)); }
bad() { fail=$((fail + 1)); printf 'FAIL: %s\n' "$*" >&2; }
check() { local name=$1; shift; if "$@"; then ok; else bad "$name"; fi; }
has() { [[ "$1" == *"$2"* ]]; }
[ -f "$SCRIPT_SRC" ] || { echo "missing $SCRIPT_SRC" >&2; exit 1; }

H=1111111111111111111111111111111111111111
H2=6666666666666666666666666666666666666666
M=3333333333333333333333333333333333333333
R=StartupBros-com/hov-stack
P=7
export P H H2 M R FIX="$TMP/fix" GH_LOG="$TMP/gh.log" GIT_LOG="$TMP/git.log" WT_LOG="$TMP/wt.log"
mkdir -p "$TMP/bin" "$FIX"

cat >"$TMP/bin/gh" <<'STUB'
#!/usr/bin/env bash
# Serve fixtures by exact argument shape; apply --jq like gh does (raw output).
printf '%s\n' "$*" >>"$GH_LOG"
jqexpr="" args=()
while [ "$#" -gt 0 ]; do
  if [ "$1" = --jq ]; then jqexpr=$2; shift 2; else args+=("$1"); shift; fi
done
set -- "${args[@]}"
serve() {
  [ -f "$1" ] || { echo "fixture missing: $1" >&2; exit 1; }
  case "$1" in
    "$FIX/pr.now.json"|"$FIX/mstate.json"|"$FIX/state.json")
      if jq -e '(.state // .data.repository.pullRequest.state) == "MERGED"' "$1" >/dev/null; then
        echo 'fixture returned MERGED' >>"$GH_LOG"
      fi ;;
  esac
  if [ -n "$jqexpr" ]; then jq -r "$jqexpr" "$1"; else cat "$1"; fi
}
count() { local n; n=$(($(cat "$FIX/$1.count" 2>/dev/null || echo 0) + 1)); echo "$n" >"$FIX/$1.count"; echo "$n"; }
head_now() { cat "$FIX/head"; }
case "$*" in
  # gh's own guess among the remotes; STUB_GH_GUESS stands in for a fork whose upstream it picks.
  "repo view --json nameWithOwner") printf '{"nameWithOwner":"%s"}\n' "${STUB_GH_GUESS:-$R}" >"$FIX/repo.json"; serve "$FIX/repo.json" ;;
  "repo set-default --view") printf '%s' "${STUB_GH_DEFAULT:-}" ;;
  "repo view https://github.com/$R.git --json nameWithOwner") printf '{"nameWithOwner":"%s"}\n' "$R" >"$FIX/repo.json"; serve "$FIX/repo.json" ;;
  "pr list --repo $R --head pr-land --state all --json number,state") serve "$FIX/list.json" ;;
  "pr view $P --repo $R --json state,isDraft,baseRefName,headRefName,headRefOid,mergeStateStatus,mergeCommit,isCrossRepository,baseRefOid")
    jq --arg h "$(head_now)" --arg b "$M" '.headRefOid = $h | .baseRefOid //= $b' "$FIX/pr.json" >"$FIX/pr.now.json"; serve "$FIX/pr.now.json" ;;
  "api --paginate repos/$R/pulls/$P/files?per_page=100") serve "$FIX/files.json" ;;
  "api --paginate repos/$R/pulls/$P/commits?per_page=100") serve "$FIX/commits.json" ;;
  "api repos/$R/compare/"*"?per_page=1")
    all="$*"; sha=${all##*...}; serve "$FIX/compare-${sha%%\?*}.json" ;;
  "api repos/$R/commits/$(head_now)") serve "$FIX/cutoff.json" ;;
  "api --paginate repos/$R/issues/$P/comments?per_page=100") serve "$FIX/issue.json" ;;
  "api --paginate repos/$R/pulls/$P/reviews?per_page=100") serve "$FIX/review.json" ;;
  "api --paginate repos/$R/pulls/$P/comments?per_page=100") serve "$FIX/inline.json" ;;
  "api repos/$R/rules/branches/main")
    case "${STUB_RULES:-file}" in
      gated) echo '{"message":"Upgrade to GitHub Pro or make this repository public to enable this feature.","status":"403"}'
        echo 'gh: Upgrade to GitHub Pro or make this repository public to enable this feature. (HTTP 403)' >&2; exit 1 ;;
      403) echo 'gh: Resource not accessible by integration (HTTP 403)' >&2; exit 1 ;;
      file) serve "$FIX/rules.json" ;;
    esac ;;
  "api repos/$R/branches/main/protection/required_status_checks")
    case "${STUB_CLASSIC:-404}" in
      404) echo 'gh: Branch not protected (HTTP 404)' >&2; exit 1 ;;
      502) echo 'gh: Bad Gateway (HTTP 502)' >&2; exit 1 ;;
      gated) echo '{"message":"Upgrade to GitHub Pro or make this repository public to enable this feature.","status":"403"}'
        echo 'gh: Upgrade to GitHub Pro or make this repository public to enable this feature. (HTTP 403)' >&2; exit 1 ;;
      403) echo 'gh: Must have admin rights to Repository. (HTTP 403)' >&2; exit 1 ;;
      file) serve "$FIX/classic.json" ;;
    esac ;;
  "pr view $P --repo $R --json headRefOid,mergeable,statusCheckRollup")
    n=$(count checks); f="$FIX/checks.json"; [ -f "$FIX/checks.$n.json" ] && f="$FIX/checks.$n.json"
    h=$(head_now); [ "${STUB_HEAD_MOVED:-0}" = 0 ] || h=$H2
    jq --arg h "$h" '.headRefOid = $h' "$f" >"$FIX/checks.now.json"; serve "$FIX/checks.now.json" ;;
  "pr view $P --repo $R --json headRefOid,baseRefOid")
    n=$(count identity)
    b=$(cat "$FIX/base")
    if [ "${STUB_BASE_MOVED:-0}" = 1 ] && [ "$n" -gt 1 ]; then b=$H2; fi
    jq -n --arg h "$(head_now)" --arg b "$b" '{headRefOid:$h,baseRefOid:$b}' >"$FIX/identity.json"
    serve "$FIX/identity.json" ;;
  "pr view $P --repo $R --json body,closingIssuesReferences")
    [ "${STUB_CLOSES_FAIL:-0}" = 0 ] || { echo 'gh: Bad Gateway (HTTP 502)' >&2; exit 1; }
    n=$(count closes); f="$FIX/closes.json"; [ -f "$FIX/closes.$n.json" ] && f="$FIX/closes.$n.json"; serve "$f" ;;
  "api repos/$R/actions/runs?head_sha="*"&per_page=100")
    n=$(count runs); f="$FIX/runs.json"; [ -f "$FIX/runs.$n.json" ] && f="$FIX/runs.$n.json"; serve "$f" ;;
  "pr merge $P --repo $R --squash --match-head-commit "*)
    all="$*"; sha=${all##* }
    [ "$sha" = "$(head_now)" ] || { echo "head mismatch: $sha" >&2; exit 1; }
    if [ -f "$FIX/behind" ]; then rm -f "$FIX/behind"; touch "$FIX/behind.seen"; echo 'head branch is not up to date' >&2; exit 1; fi
    if [ "${STUB_MERGE_RC:-0}" != 0 ]; then
      [ "${STUB_MERGE_LANDED:-0}" = 0 ] || touch "$FIX/merged"   # GitHub merged, the client errored
      echo 'merge blocked by ruleset' >&2; exit 1
    fi
    if [ -n "${STUB_QUEUE_READS:-}" ]; then touch "$FIX/queued"; else touch "$FIX/merged"; fi ;;
  "pr view $P --repo $R --json state,mergeStateStatus")
    if [ -f "$FIX/merged" ]; then printf '{"state":"MERGED","mergeStateStatus":"UNKNOWN"}\n' >"$FIX/mstate.json"
    elif [ -f "$FIX/behind.seen" ]; then rm -f "$FIX/behind.seen"; printf '{"state":"OPEN","mergeStateStatus":"BEHIND"}\n' >"$FIX/mstate.json"
    else printf '{"state":"OPEN","mergeStateStatus":"%s"}\n' "${STUB_MERGE_STATE:-BLOCKED}" >"$FIX/mstate.json"; fi
    serve "$FIX/mstate.json" ;;
  "pr update-branch $P --repo $R") echo "$H2" >"$FIX/head"; echo 'branch updated' ;;
  "pr view $P --repo $R --json headRefOid")
    printf '{"headRefOid":"%s"}\n' "$(head_now)" >"$FIX/headonly.json"; serve "$FIX/headonly.json" ;;
  "api graphql -f owner=${R%/*} -f name=${R#*/} -F number=$P -f query="*)
    # A queued PR reads OPEN and in the queue for STUB_QUEUE_READS reads; then STUB_QUEUE_THEN:
    # landed (default), dropped or closed.
    n=$(count state)
    state=OPEN inq=false oid=null
    if [ -f "$FIX/queued" ] && [ ! -f "$FIX/merged" ]; then
      if [ "$n" -le "$STUB_QUEUE_READS" ]; then inq=true
      else
        case "${STUB_QUEUE_THEN:-landed}" in
          landed) touch "$FIX/merged" ;;
          dropped) ;;
          closed) state=CLOSED ;;
        esac
      fi
    fi
    if [ -f "$FIX/merged" ]; then state=MERGED oid="{\"oid\":\"$M\"}"; fi
    printf '{"data":{"repository":{"pullRequest":{"state":"%s","isInMergeQueue":%s,"mergeCommit":%s}}}}\n' \
      "$state" "$inq" "$oid" >"$FIX/state.json"
    serve "$FIX/state.json" ;;
  *) echo "unexpected gh call: $*" >&2; exit 91 ;;
esac
STUB
cat >"$TMP/bin/git" <<'STUB'
#!/usr/bin/env bash
printf '%s\n' "$*" >>"$GIT_LOG"
case "$*" in
  "--no-replace-objects -C "*)
    shift 3
    case "$*" in
      'rev-parse HEAD') printf '%s\n' "$H" ;;
      'rev-list '*)
        printf '%s\n' "$H"
        if [ "${STUB_REBASED:-0}" != 1 ]; then printf '%s\n' aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa; fi ;;
      'merge-base --all '*) printf '%s\n' "$M" ;;
      'merge-base '*) printf '%s\n' "$2" ;;
      'diff '*--name-only*) printf 'amount.py\0' ;;
      'diff '*) printf 'diff --git a/amount.py b/amount.py\n@@ -1 +1 @@\n-old\n+new\n' ;;
      'log '*) printf 'Review-test: test_price | before: 1 != 2 | after: 2 == 2\n' ;;
      *) exit 92 ;;
    esac ;;
  "rev-parse --abbrev-ref HEAD") echo "${STUB_GIT_BRANCH:-main}" ;;
  "symbolic-ref --quiet HEAD") printf 'refs/heads/%s\n' "${STUB_GIT_BRANCH:-pr-land}" ;;
  "remote get-url origin") echo "https://github.com/$R.git" ;;
  # The local tip moves only when a fast-forward runs (STUB_GIT_FF_STUCK: it exits 0 and stays).
  "rev-parse HEAD") if [ -f "$FIX/git-tip" ]; then cat "$FIX/git-tip"; else echo "${STUB_GIT_TIP:-$H}"; fi ;;
  "rev-parse --show-toplevel") echo "$FIX/checkout" ;;
  "fetch -q origin refs/pull/7/head") exit "${STUB_GIT_FETCH_RC:-0}" ;;
  # STUB_GIT_OBJ_RC: the fetch succeeded but did not bring the head (a trailing refs/pull/N/head).
  "cat-file -e "[0-9a-f]*"^{commit}") exit "${STUB_GIT_OBJ_RC:-0}" ;;
  "merge -q --ff-only --no-autostash --no-overwrite-ignore "[0-9a-f]*)
    [ "${STUB_GIT_FF_RC:-0}" = 0 ] || exit "$STUB_GIT_FF_RC"
    all="$*"; [ "${STUB_GIT_FF_STUCK:-0}" = 1 ] || echo "${all##* }" >"$FIX/git-tip" ;;
  *) echo "unexpected git call: $*" >&2; exit 92 ;;
esac
STUB
cat >"$TMP/bin/wt-done" <<'STUB'
#!/usr/bin/env bash
printf 'DRY_RUN=%s\n' "${DRY_RUN:-unset}" >>"$WT_LOG"
echo "      activation: settings applied"
exit "${STUB_WTDONE_RC:-0}"
STUB
# sleep sleeps as usual; with STUB_THAW_AFTER=N it first removes every merge freeze once the
# checks have been read N times, so a case can end a freeze while pr-land waits on it.
printf '#!/usr/bin/env bash\nif [ -n "${STUB_THAW_AFTER:-}" ] && [ "$(cat "$FIX/checks.count" 2>/dev/null || echo 0)" -ge "$STUB_THAW_AFTER" ]; then rm -f "$MERGE_FREEZE_DIR"/*.json; fi\nexec %q "$@"\n' \
  "$(command -v sleep)" >"$TMP/bin/sleep"
chmod +x "$TMP/bin/gh" "$TMP/bin/git" "$TMP/bin/wt-done" "$TMP/bin/sleep"
# Closed PATH: only the tools the script and the stubs use.
for name in bash jq mktemp rm cat head touch grep tr cut dirname date python3 sha256sum wc mkdir awk; do
  ln -s "$(command -v "$name")" "$TMP/bin/$name"
done
cp "$SCRIPT_SRC" "$TMP/pr-land.sh"
cp "$ROOT/scripts/merge-freeze.sh" "$TMP/merge-freeze.sh"
mkdir -p "$TMP/lib"
cp "$ROOT/scripts/lib/gh-repo-helpers.sh" "$TMP/lib/"
SCRIPT="$TMP/pr-land.sh"

check_run() {   # name status conclusion [workflow] [completedAt]
  jq -nc --arg n "$1" --arg s "$2" --arg c "$3" --arg w "${4:-CI}" --arg t "${5:-2026-11-19T10:00:00Z}" \
    '{__typename: "CheckRun", name: $n, status: $s, conclusion: (if $c == "" then null else $c end),
      workflowName: $w, completedAt: (if $s == "COMPLETED" then $t else "0001-01-01T00:00:00Z" end),
      detailsUrl: "https://github.com/x/actions/runs/1/job/\($n | length)"}'
}
rollup() { jq -s '{headRefOid: "x", mergeable: "MERGEABLE", statusCheckRollup: .}'; }
runs_done() { echo '{"workflow_runs":[{"name":"CI","status":"completed"}]}'; }
runs_going() { echo '{"workflow_runs":[{"name":"CI","status":"completed"},{"name":"Deploy preview","status":"in_progress"}]}'; }
green() {
  { check_run 'Trusted syntax and policy' COMPLETED SUCCESS; check_run 'Pinned sources' COMPLETED SUCCESS
    check_run 'Public PR data check' COMPLETED SKIPPED; } | rollup
}

reset_case() {
  export H=1111111111111111111111111111111111111111 R=StartupBros-com/hov-stack P=7
  unset STUB_BASE_MOVED PRO_GATE_HOME STUB_PRO_PREPARE_FAIL STUB_PRO_QUERY_FAIL
  SCRIPT="$TMP/pr-land.sh"
  cp "$ROOT/scripts/pr-land-review-substitutions.json" "$TMP/pr-land-review-substitutions.json"
  rm -rf "$FIX"; mkdir -p "$FIX"; : >"$GH_LOG"; : >"$GIT_LOG"; : >"$WT_LOG"
  unset STUB_RULES STUB_CLASSIC STUB_HEAD_MOVED STUB_MERGE_RC STUB_MERGE_LANDED STUB_MERGE_STATE STUB_QUEUE_READS STUB_QUEUE_THEN
  unset STUB_GIT_BRANCH STUB_GIT_TIP STUB_GIT_FF_RC STUB_GIT_FF_STUCK STUB_GIT_FETCH_RC STUB_GIT_OBJ_RC STUB_WTDONE_RC STUB_CLOSES_FAIL CLAUDE_LOOP_GUARD STUB_THAW_AFTER
  export PR_LAND_POLL_SECONDS=0 PR_LAND_WT_DONE="$TMP/bin/wt-done" PRO_GATE_ROUNDS_DIR="$FIX/rounds"
  # Merge freezes live under the case's own folder, never the operator's, and this run is one session.
  export MERGE_FREEZE_DIR="$FIX/freeze" CLAUDE_CODE_SESSION_ID=pr-land-test-self
  mkdir -p "$FIX/rounds"
  echo "$H" >"$FIX/head"
  jq -n '{state: "OPEN", isDraft: false, baseRefName: "main", headRefName: "pr-land", headRefOid: "x",
    mergeStateStatus: "CLEAN", mergeCommit: null, isCrossRepository: false}' >"$FIX/pr.json"
  echo '[{"filename":"scripts/pr-land.sh"},{"filename":"tests/pr-land.test.sh"}]' >"$FIX/files.json"
  jq -n '[{type: "deletion"}, {type: "required_status_checks", parameters: {strict_required_status_checks_policy: false,
    required_status_checks: [{context: "Trusted syntax and policy"}, {context: "Pinned sources"}]}}]' >"$FIX/rules.json"
  printf '%s\n' '{"commit":{"committer":{"date":"2026-11-19T10:00:00Z"}}}' >"$FIX/cutoff.json"
  for page in issue review inline; do echo '[]' >"$FIX/$page.json"; done
  green >"$FIX/checks.json"
  runs_done >"$FIX/runs.json"
  closes 'Adds a guard.' >"$FIX/closes.json"
}
closes() {   # body [owner/name#N ...]: the PR body, and each issue GitHub lists as closing
  local body=$1; shift
  printf '%s\n' "$@" | jq -R -s --arg b "$body" '{body: $b, closingIssuesReferences: [split("\n")[]
    | select(length > 0) | capture("^(?<o>[^/]+)/(?<n>[^#]+)#(?<k>[0-9]+)$")
    | {number: (.k | tonumber), repository: {name: .n, owner: {login: .o}},
       url: "https://github.com/\(.o)/\(.n)/issues/\(.k)"}]}'
}
# The first body line of #821's first incident, with the other repo renamed.
PROSE_1382='Adds step 8 to the return path. This is the fix example-org/widgets#1459 asks for now that ai-bench is parked.'
run() { OUT=$(PATH="$TMP/bin" bash "$SCRIPT" "$@" 2>"$TMP/err"); RC=$?; ERR=$(cat "$TMP/err"); }
merges() { grep -c -F -- 'pr merge' "$GH_LOG" || true; }
merges_at() { grep -c -F -- "--match-head-commit $1" "$GH_LOG" || true; }
gh_calls() { wc -l <"$GH_LOG" | tr -d ' '; }
comment_order() {
  awk -v want="$1" '/^fixture returned MERGED$/ {confirmed=1}
    /^api / && (/\/comments\?/ || /\/reviews\?/ || /\/commits\/[a-f0-9]/) {n++; if (!confirmed) early=1}
    END {exit (early || n != want)}' "$GH_LOG"
}
reads() { cat "$FIX/$1.count" 2>/dev/null || echo 0; }
one_line() { [ "$(printf '%s\n' "$OUT" | wc -l | tr -d ' ')" = 1 ]; }
landed() {   # name: exit 0, one stdout line "merged <M>", exactly one merge of $2 (default H)
  local name=$1 at=${2:-$H}
  check "$name: exit 0 (got $RC; $OUT; $ERR)" test "$RC" -eq 0
  check "$name: stdout is the one verdict line" one_line
  check "$name: verdict names the merge commit" has "$OUT" "merged $M"
  check "$name: exactly one merge call" test "$(merges)" = 1
  check "$name: the merge matched head ${at:0:6}" test "$(merges_at "$at")" = 1
}
refused() {  # name rc reason [args...]: that exit, the reason on stdout, no merge call
  local name=$1 want=$2 reason=$3; shift 3
  run "$@"
  check "$name: exit $want (got $RC; $OUT; $ERR)" test "$RC" -eq "$want"
  check "$name: names the reason" has "$OUT" "$reason"
  check "$name: one stdout line" one_line
  check "$name: no merge call" test "$(merges)" = 0
}

# Expired round summaries must not discard an authenticated, applicable review.
# A fixture runtime emits decisions through the real shared reducer/validator.
durable_case() {
  reset_case
  export PRO_GATE_HOME="$FIX/runtime" PG_TEST_DECISION="$FIX/decision.json"
  SCRIPT="$FIX/scripts/pr-land.sh"
  local plugin="$FIX/plugins/pro-gate"
  mkdir -p "$PRO_GATE_HOME" "$FIX/scripts/lib" "$plugin/.claude-plugin" "$plugin/skills/pro-gate/scripts"
  cp "$SCRIPT_SRC" "$SCRIPT"
  cp "$ROOT/scripts/merge-freeze.sh" "$ROOT/scripts/pr-land-review-substitutions.json" "$FIX/scripts/"
  cp "$ROOT/scripts/lib/gh-repo-helpers.sh" "$ROOT/scripts/lib/pr_review_peer.py" "$ROOT/scripts/lib/pr_review_decision.py" "$FIX/scripts/lib/"
  cp "$ROOT/plugins/pro-gate/.claude-plugin/plugin.json" "$plugin/.claude-plugin/"
  cp "$ROOT/plugins/pro-gate/skills/pro-gate/review-decision-v1.json" "$plugin/skills/pro-gate/"
  cp "$ROOT/plugins/pro-gate/skills/pro-gate/scripts/resolve-identity.sh" "$plugin/skills/pro-gate/scripts/"
  cp "$ROOT/plugins/pro-gate/lib/pro-gate-lib.sh" "$PRO_GATE_HOME/lib.sh"
  mkdir -p "$plugin/lib"
  cp "$ROOT/plugins/pro-gate/lib/pro-gate-lib.sh" "$plugin/lib/"
  cp "$ROOT/plugins/pro-gate/skills/pro-gate/review-decision-v1.json" "$PRO_GATE_HOME/review-decision-v1.json"
  jq -r .version "$ROOT/plugins/pro-gate/.claude-plugin/plugin.json" >"$PRO_GATE_HOME/VERSION"
  cat >"$PRO_GATE_HOME/oracle-review.sh" <<'STUB'
#!/usr/bin/env bash
printf '%s\n' "$*" >>"$FIX/pro.calls"
case "$1" in
  --prepare-review-evidence)
    [ "${STUB_PRO_PREPARE_FAIL:-0}" = 0 ] || exit 1
    mkdir "$2" || exit 1
    printf 'fixture patch\n' >"$2/endpoint.patch"
    # Evidence for the head pr-land names (its last argument, --candidate-head's value).
    jq -n --arg h "${@: -1}" --arg b "$M" '{metadata:{target:{head_oid:$h,base_oid:$b}}}' >"$2/pr-evidence.json"
    ;;
  --review-facts) cat "$FIX/original.json" ;;
  --review-decision)
    [ "${STUB_PRO_QUERY_FAIL:-0}" = 0 ] || exit 1
    [ -f "$PRO_GATE_REVIEW_ENDPOINT_PATCH" ] && [ -f "$PRO_GATE_REVIEW_PR_EVIDENCE" ] || exit 1
    # A decision kept for the evidence's head (PG_TEST_DECISION.<oid>) wins over the default one.
    h=$(jq -r .metadata.target.head_oid "$PRO_GATE_REVIEW_PR_EVIDENCE")
    if [ -f "$PG_TEST_DECISION.$h" ]; then cat "$PG_TEST_DECISION.$h"; else cat "$PG_TEST_DECISION"; fi
    ;;
  *) exit 99 ;;
esac
STUB
  chmod +x "$PRO_GATE_HOME/oracle-review.sh"
  jq --slurpfile identity "$PRO_GATE_HOME/review-decision-v1.json" --arg h "$H" --arg r "$R" --argjson p "$P" '
    .base_facts * (.cases[] | select(.expected.reason == "current-ship-is-merge-eligible") | .patch)
    | .contract = $identity[0]
    | .target = {host:"github.com",owner:($r|split("/")[0]),repo:($r|split("/")[1]),pr:$p,head_oid:$h}
    | .open_blocking = 0
  ' "$ROOT/plugins/pro-gate/tests/fixtures/review-decision/v1/corpus.json" >"$FIX/facts.json"
  ( . "$PRO_GATE_HOME/lib.sh"; pg_review_decision_reduce "$(cat "$FIX/facts.json")" ) >"$PG_TEST_DECISION"
  echo "$M" >"$FIX/base"
}

durable_case
run 7 --repo "$R" --pro
landed 'expired summary with applicable retained SHIP'
check 'retained review never recreates summary' test ! -e "$FIX/rounds/StartupBros-com-hov-stack-7.last"
check 'retained review queried twice, including after CI' test "$(grep -c -F -- --review-decision "$FIX/pro.calls")" = 2
check 'retained review never requests an effect' bash -c '! grep -q -F -- --review-decision-effect "$1"' _ "$FIX/pro.calls"
check 'retained review uses full PR URL' grep -q -F -- "--pr https://github.com/$R/pull/$P" "$FIX/pro.calls"

durable_case
mkdir -p "$FIX/installed"
ln -s "$FIX/scripts" "$FIX/installed/scripts"
SCRIPT="$FIX/installed/scripts/pr-land.sh"
run 7 --repo "$R" --pro
landed 'retained review through installed scripts symlink'

mutate_decision() { jq "$1" "$PG_TEST_DECISION" >"$FIX/mutated" && mv "$FIX/mutated" "$PG_TEST_DECISION"; }
regenerate_decision() { ( . "$PRO_GATE_HOME/lib.sh"; pg_review_decision_reduce "$(cat "$FIX/facts.json")" ) >"$PG_TEST_DECISION"; }
mutate_facts() { jq "$1" "$FIX/facts.json" >"$FIX/mutated" && mv "$FIX/mutated" "$FIX/facts.json"; regenerate_decision; }

durable_case; export STUB_PRO_PREPARE_FAIL=1
refused 'retained review: proof failure' 1 'could not be prepared' 7 --repo "$R" --pro
durable_case; export STUB_PRO_QUERY_FAIL=1
refused 'retained review: query failure' 1 'could not be read' 7 --repo "$R" --pro
durable_case; export STUB_GIT_TIP="$H2"
refused 'retained review: wrong local head' 1 'must run from PR' 7 --repo "$R" --pro
durable_case; echo invalid >"$PG_TEST_DECISION"
refused 'retained review: malformed output' 1 'invalid or incompatible' 7 --repo "$R" --pro
durable_case; cp "$PG_TEST_DECISION" "$FIX/another"; cat "$FIX/another" >>"$PG_TEST_DECISION"
refused 'retained review: multiple JSON documents' 1 'invalid or incompatible' 7 --repo "$R" --pro
durable_case; mutate_decision '.contract.contract_digest = "bad"'
refused 'retained review: incompatible contract' 1 'invalid or incompatible' 7 --repo "$R" --pro
durable_case; echo 0.0.0 >"$PRO_GATE_HOME/VERSION"
refused 'retained review: runtime version mismatch' 1 'runtime version differs' 7 --repo "$R" --pro
durable_case; echo '{}' >"$PRO_GATE_HOME/review-decision-v1.json"
refused 'retained review: runtime identity mismatch' 1 'runtime identity differs' 7 --repo "$R" --pro
durable_case; mutate_facts '.target.pr = 8'
refused 'retained review: valid decision for another PR' 1 'does not authorize' 7 --repo "$R" --pro
durable_case; mutate_facts '.target.repo = "other"'
refused 'retained review: valid decision for another repository' 1 'does not authorize' 7 --repo "$R" --pro
durable_case; mutate_facts '.target.head_oid = "6666666666666666666666666666666666666666"'
refused 'retained review: valid decision for another head' 1 'does not authorize' 7 --repo "$R" --pro
durable_case; mutate_facts '.prior_review.applicable = false | .governor.granted = false'
refused 'retained review: typed stop' 1 'does not authorize' 7 --repo "$R" --pro
durable_case; mutate_facts '.prior_review.verdict = "FIX-FIRST" | .open_blocking = 1'
refused 'retained review: open blocker' 1 'does not authorize' 7 --repo "$R" --pro-fixed --pro
check 'no record, --pro-fixed: says it was not applied and why' has "$OUT" '--pro-fixed was not applied: PR #7 has no Pro rounds record'
durable_case; mutate_facts '.prior_review.verdict = "FIX-FIRST" | .open_blocking = 1'
refused 'retained review: open blocker, no --pro-fixed' 1 'does not authorize' 7 --repo "$R" --pro
check 'no record, no --pro-fixed: no --pro-fixed note' bash -c '[[ "$1" != *pro-fixed* ]]' _ "$OUT"
durable_case; mutate_facts '.prior_review.verdict = "FIX-FIRST" | .open_blocking = 1'
mutate_decision '.action = "allow-existing-merge-workflow" | .effect_request.action = .action | .effect_request.effect = .action | .effect_request.execution_class = "report-only"'
refused 'retained review: fabricated outer allow fails reducer replay' 1 'invalid or incompatible' 7 --repo "$R" --pro
durable_case; export STUB_BASE_MOVED=1
refused 'retained review: base changes before merge' 1 'target changed' 7 --repo "$R" --pro
durable_case; export STUB_HEAD_MOVED=1
refused 'retained review: head changes during CI' 2 'head moved' 7 --repo "$R" --pro
durable_case; check_run 'Trusted syntax and policy' COMPLETED FAILURE | rollup >"$FIX/checks.json"
refused 'retained review: red CI remains red' 1 'red:' 7 --repo "$R" --pro
durable_case; closes 'still not closed: #12' "$R#12" >"$FIX/closes.json"
refused 'retained review: prose-close guard remains' 1 'would close' 7 --repo "$R" --pro
durable_case; export CLAUDE_LOOP_GUARD=1
refused 'retained review: loop remains fenced' 1 'CLAUDE_LOOP_GUARD=1' 7 --repo "$R" --pro
durable_case; export STUB_QUEUE_READS=2
jq '. + [{type:"merge_queue"}]' "$FIX/rules.json" >"$FIX/new"; mv "$FIX/new" "$FIX/rules.json"
run 7 --repo "$R" --pro
landed 'retained review preserves ordinary merge queue support'
durable_case; mutate_facts '.prior_review.verdict = "FIX-FIRST"'
printf '1795000000\t0\t0\nhead\t%s\nverdict\tFIX-FIRST\n' "$H" >"$FIX/rounds/StartupBros-com-hov-stack-7.last"
refused 'FIX-FIRST with zero counts but no deferred findings' 1 'fix-first-without-findings' 7 --repo "$R" --pro
durable_case; mutate_facts '.prior_review.verdict = "FIX-FIRST" | .deferred_count = 1 | .deferred_findings = [{severity:"P2",text:"Optional follow-up"}]'
run 7 --repo "$R" --pro
landed 'retained FIX-FIRST with proven zero blockers and only deferred findings'
durable_case; mutate_facts '.open_blocking = null'
refused 'retained review: unavailable blocker count is not zero' 1 'does not authorize' 7 --repo "$R" --pro

# #1552: on a strict base pr-land updates a behind PR itself; the retained check then runs at
# the new head, so the PR's own worktree is fast-forwarded to it first. Each case: the retained
# review passes at H, the update moves the PR to H2, and the runtime holds a decision for H2
# from the real reducer unless the case says otherwise.
decision_for_h2() {
  jq --arg h "$H2" '.target.head_oid = $h' "$FIX/facts.json" >"$FIX/facts.h2.json"
  ( . "$PRO_GATE_HOME/lib.sh"; pg_review_decision_reduce "$(cat "$FIX/facts.h2.json")" ) >"$PG_TEST_DECISION.$H2"
}
behind_durable_case() {
  durable_case
  export STUB_GIT_BRANCH=pr-land
  jq '.[1].parameters.strict_required_status_checks_policy = true' "$FIX/rules.json" >"$FIX/r.json" && mv "$FIX/r.json" "$FIX/rules.json"
  jq '.mergeStateStatus = "BEHIND"' "$FIX/pr.json" >"$FIX/p.json" && mv "$FIX/p.json" "$FIX/pr.json"
  decision_for_h2
}
ff_calls() { grep -c -F -- 'merge -q --ff-only' "$GIT_LOG" || true; }
ff_to() { grep -q -x -F "merge -q --ff-only --no-autostash --no-overwrite-ignore $1" "$GIT_LOG"; }
behind_durable_case
run 7 --repo "$R" --pro --no-closeout
landed 'retained review after its own branch update' "$H2"
check 'own update: fast-forwarded the worktree to the new head' ff_to "$H2"
check 'own update: one fast-forward' test "$(ff_calls)" = 1
check 'own update: proof prepared for the new head' grep -q -F -- "--candidate-head $H2" "$FIX/pro.calls"
check 'own update: never merged the old head' test "$(merges_at "$H")" = 0
# The same, with closeout: the tip is already the merged head, so no second fast-forward.
behind_durable_case
run 7 --repo "$R" --pro
landed 'own update, then closeout' "$H2"
check 'own update, then closeout: one fast-forward in all' test "$(ff_calls)" = 1
check 'own update, then closeout: wt-done ran' test "$(cat "$WT_LOG")" = 'DRY_RUN=0'
# GitHub says BEHIND only at the merge: the in-loop update moves the head, and the retained
# check fast-forwards again before the second merge attempt.
durable_case; export STUB_GIT_BRANCH=pr-land; touch "$FIX/behind"; decision_for_h2
run 7 --repo "$R" --pro --no-closeout
check 'behind at merge, retained: exit 0' test "$RC" -eq 0
check 'behind at merge, retained: merged the new head' test "$(merges_at "$H2")" = 1
check 'behind at merge, retained: fast-forwarded to it' ff_to "$H2"
behind_durable_case; rm -f "$PG_TEST_DECISION.$H2"
refused 'own update: a decision for the old head only' 1 'does not authorize' 7 --repo "$R" --pro --no-closeout
behind_durable_case; export STUB_GIT_FF_RC=1
refused 'own update: worktree cannot fast-forward' 1 'cannot fast-forward' 7 --repo "$R" --pro --no-closeout
behind_durable_case; export STUB_GIT_FF_STUCK=1
refused 'own update: fast-forward left the tip behind' 1 'must run from PR' 7 --repo "$R" --pro --no-closeout
check 'tip left behind: the fast-forward named the new head' ff_to "$H2"
behind_durable_case; export STUB_GIT_FETCH_RC=1
refused 'own update: fetch failed' 2 'could not fetch PR #7' 7 --repo "$R" --pro --no-closeout
behind_durable_case; export STUB_GIT_OBJ_RC=1
refused 'own update: the fetch did not bring the head' 2 'could not fetch PR #7' 7 --repo "$R" --pro --no-closeout
check 'head not fetched: never fast-forwarded' test "$(ff_calls)" = 0
behind_durable_case; export STUB_GIT_BRANCH=main
refused 'own update: not the PR worktree' 1 'must run from PR' 7 --repo "$R" --pro --no-closeout
check 'not the PR worktree: never fast-forwarded' test "$(ff_calls)" = 0
# A fork's head branch named like the local one: not this worktree's branch.
behind_durable_case
jq '.isCrossRepository = true' "$FIX/pr.json" >"$FIX/p.json" && mv "$FIX/p.json" "$FIX/pr.json"
refused 'own update: a fork PR' 1 'must run from PR' 7 --repo "$R" --pro --no-closeout
check 'fork PR: never fast-forwarded' test "$(ff_calls)" = 0
behind_durable_case; jq 'del(.isCrossRepository)' "$FIX/pr.json" >"$FIX/p.json" && mv "$FIX/p.json" "$FIX/pr.json"
refused 'own update: fork field missing counts as a fork' 1 'must run from PR' 7 --repo "$R" --pro --no-closeout
# --pro-fixed's note belongs to a missing record only, never to one without a head.
durable_case; mutate_facts '.prior_review.verdict = "FIX-FIRST" | .open_blocking = 1'
printf '1795000000\t0\t0\n' >"$FIX/rounds/StartupBros-com-hov-stack-7.last"
refused 'record without a head, --pro-fixed' 1 'does not authorize' 7 --repo "$R" --pro-fixed --pro
check 'record without a head: no missing-record note' bash -c '[[ "$1" != *"no Pro rounds record"* ]]' _ "$OUT"

# --- Landing cases.
reset_case; run 7 --repo "$R"
landed 'green, not in the worktree'
check 'not in the worktree: wt-done not run' test ! -s "$WT_LOG"
check 'not in the worktree: says closeout skipped' has "$ERR" 'closeout skipped'
check 'green needs two green reads' test "$(reads checks)" = 2

# Stream two page arrays as gh does, including a repeated ID and a second-page-only ID.
comment_pages() {
  local before=2026-11-19T09:59:59Z at=2026-11-19T10:00:00Z after=2026-11-19T10:00:01Z
  local bait='https://untrusted.invalid/$(touch "$FIX/executed")'
  jq -nc --arg b "$before" --arg t "$at" --arg a "$after" --arg bait "$bait" '
    def c($id;$date): {id:$id,created_at:$date,body:$bait,html_url:$bait};
    [c(1;$b),c(2;$t),c(3;$a)], [c(3;$a),c(4;$a)]' >"$FIX/issue.json"
  jq -nc --arg b "$before" --arg t "$at" --arg a "$after" --arg bait "$bait" '
    def r($id;$date;$body;$state): {id:$id,submitted_at:$date,body:$body,state:$state,html_url:$bait};
    [r(5;$b;$bait;"COMMENTED"),r(6;$t;$bait;"COMMENTED"),r(7;$a;"";"APPROVED"),
     r(8;$a;" \n\t";"COMMENTED"),r(9;$a;$bait;"PENDING"),r(10;$a;$bait;"COMMENTED")]' >"$FIX/review.json"
  jq -nc --arg b "$before" --arg t "$at" --arg a "$after" --arg bait "$bait" '
    def c($id;$date): {id:$id,created_at:$date,body:$bait,html_url:$bait};
    [c(11;$b),c(12;$t),c(13;$a)]' >"$FIX/inline.json"
}
advisory='comments after head commit date (push-time proxy): '
reset_case; comment_pages; run 7 --repo "$R"
landed 'comment pages'
check 'ordinary merge: comment reads after confirmation' comment_order 4
base="https://github.com/$R/pull/$P#"
# Compare as an unordered list, preserving duplicates; neither missing nor extra links may pass.
expected=$(printf '%s\n' "${base}issuecomment-3" "${base}issuecomment-4" "${base}pullrequestreview-10" "${base}discussion_r13" | LC_ALL=C sort)
actual=$(printf '%s\n' "${OUT#*"$advisory"}" | tr ' ' '\n' | LC_ALL=C sort)
check 'post-head comments: exactly the canonical links across all pages' test "$actual" = "$expected"
check 'comment bodies and supplied URLs not printed' test "${OUT}${ERR}" = "${OUT//untrusted.invalid/}${ERR//untrusted.invalid/}"
check 'comment bodies and supplied URLs not executed' test ! -e "$FIX/executed"
for source in cutoff issue review inline; do
  reset_case; comment_pages; export STUB_GIT_BRANCH=pr-land
  rm "$FIX/$source.json"; run 7 --repo "$R"
  landed "missing $source"
  check "missing $source: unavailable, not a partial list" test "${OUT##*"$advisory"}" = unavailable
  check "missing $source: wt-done still ran once" test "$(cat "$WT_LOG")" = 'DRY_RUN=0'
done

reset_case; export STUB_GIT_BRANCH=pr-land; run 7 --repo "$R"
landed 'from its worktree'
check 'worktree: wt-done ran once with DRY_RUN=0' test "$(cat "$WT_LOG")" = 'DRY_RUN=0'
check 'worktree: activation line kept on stderr' has "$ERR" 'activation: settings applied'
check 'worktree: tip already the head, no fetch' bash -c '! grep -q -F fetch "$1"' _ "$GIT_LOG"

reset_case; export STUB_GIT_BRANCH=pr-land STUB_GIT_TIP=$H2; run 7 --repo "$R"
landed 'worktree tip behind the merged head'
check 'tip behind: fast-forwarded to the PR head' grep -q -x -F "merge -q --ff-only --no-autostash --no-overwrite-ignore $H" "$GIT_LOG"
check 'tip behind: then wt-done' test "$(cat "$WT_LOG")" = 'DRY_RUN=0'

reset_case; export STUB_GIT_BRANCH=pr-land STUB_GIT_TIP=$H2 STUB_GIT_FF_RC=1; run 7 --repo "$R"
check 'tip cannot fast-forward: exit 4' test "$RC" -eq 4
check 'tip cannot fast-forward: still says merged' has "$OUT" "merged $M"
check 'tip cannot fast-forward: wt-done not run' test ! -s "$WT_LOG"

# A tip past the merged head: the fast-forward says "already up to date" and exits 0.
reset_case; export STUB_GIT_BRANCH=pr-land STUB_GIT_TIP=$H2 STUB_GIT_FF_STUCK=1; run 7 --repo "$R"
check 'tip past the head: exit 4' test "$RC" -eq 4
check 'tip past the head: still says merged' has "$OUT" "merged $M"
check 'tip past the head: says why' has "$ERR" 'is past PR #7'"'"'s merged head'
check 'tip past the head: wt-done not run' test ! -s "$WT_LOG"

reset_case; export STUB_GIT_BRANCH=pr-land STUB_WTDONE_RC=3; run 7 --repo "$R"
check 'wt-done fails: exit 4' test "$RC" -eq 4
check 'wt-done fails: advisory retained' has "$OUT" "${advisory}none"
check 'wt-done fails: verdict says so' has "$OUT" 'wt-done failed, exit 3'

reset_case; export STUB_QUEUE_READS=2
jq '. + [{type: "merge_queue"}]' "$FIX/rules.json" >"$FIX/r.json" && mv "$FIX/r.json" "$FIX/rules.json"
run 7 --repo "$R"
landed 'merge queue: queued, then landed'
check 'queued merge: comment reads after confirmation' comment_order 4
check 'merge queue: said it waited in the queue' has "$ERR" 'merge queue'

reset_case; export STUB_QUEUE_READS=2 STUB_QUEUE_THEN=dropped
run 7 --repo "$R"
check 'merge queue dropped the PR: exit 1' test "$RC" -eq 1
check 'merge queue dropped the PR: says it left the queue' has "$OUT" "blocked: PR #7 left main's merge queue"
check 'merge queue dropped the PR: one merge request, not retried' test "$(merges)" = 1
reset_case; export STUB_QUEUE_READS=50
run 7 --repo "$R" --queue-wait 0
check 'still queued at the deadline: exit 3' test "$RC" -eq 3
check 'still queued: no comment reads' comment_order 0

# A strict base with no queue and a behind PR: update once, wait at the new head, merge it.
reset_case
jq '.[1].parameters.strict_required_status_checks_policy = true' "$FIX/rules.json" >"$FIX/r.json" && mv "$FIX/r.json" "$FIX/rules.json"
jq '.mergeStateStatus = "BEHIND"' "$FIX/pr.json" >"$FIX/p.json" && mv "$FIX/p.json" "$FIX/pr.json"
run 7 --repo "$R"
landed 'behind on a strict base' "$H2"
check 'behind: never merged the old head' test "$(merges_at "$H")" = 0
check 'behind: one branch update' test "$(grep -c -F 'pr update-branch' "$GH_LOG")" = 1

# GitHub says BEHIND only at the merge: update, re-wait, merge the new head.
reset_case; touch "$FIX/behind"; run 7 --repo "$R"
check 'behind at merge: exit 0' test "$RC" -eq 0
check 'behind at merge: last merge at the new head' test "$(merges_at "$H2")" = 1
reset_case; touch "$FIX/behind"
run 7 --repo "$R" --updates 0
check 'behind, no updates allowed: exit 1' test "$RC" -eq 1
check 'behind, no updates allowed: says behind' has "$OUT" 'still behind'
check 'behind, no updates allowed: no branch update' bash -c '! grep -q -F update-branch "$1"' _ "$GH_LOG"

reset_case
jq --arg m "$M" '.state = "MERGED" | .mergeCommit = {oid: $m}' "$FIX/pr.json" >"$FIX/p.json" && mv "$FIX/p.json" "$FIX/pr.json"
run 7 --repo "$R"
check 'already merged: exit 0' test "$RC" -eq 0
check 'already merged: names the merge' has "$OUT" "merged $M"
check 'already merged: no merge call' test "$(merges)" = 0
check 'already merged: comment reads after confirmation' comment_order 4
check 'already merged: reports no comments' has "$OUT" "${advisory}none"

reset_case; export STUB_MERGE_RC=1 STUB_MERGE_LANDED=1; run 7 --repo "$R"
check 'merge command failed but GitHub merged: exit 0' test "$RC" -eq 0
check 'merge command failed but GitHub merged: names the merge' has "$OUT" "merged $M"

# Checks pending at first, then green.
reset_case
{ check_run 'Trusted syntax and policy' IN_PROGRESS ''; check_run 'Pinned sources' QUEUED ''; } | rollup >"$FIX/checks.1.json"
run 7 --repo "$R"
landed 'pending, then green'
check 'pending, then green: three reads' test "$(reads checks)" = 3

# A re-run that passed replaces the failure it re-ran.
reset_case
{ check_run 'Trusted syntax and policy' COMPLETED FAILURE CI 2026-11-19T09:00:00Z
  check_run 'Trusted syntax and policy' COMPLETED SUCCESS CI 2026-11-19T09:30:00Z
  check_run 'Pinned sources' COMPLETED SUCCESS; } | rollup >"$FIX/checks.json"
run 7 --repo "$R"
landed 'a passing re-run replaces its failure'

# A classic-protection-only required context that reports green.
reset_case; export STUB_CLASSIC=file
echo '{"strict": false, "contexts": ["contract"], "checks": [{"context": "contract", "app_id": 1}]}' >"$FIX/classic.json"
{ check_run 'Trusted syntax and policy' COMPLETED SUCCESS; check_run 'Pinned sources' COMPLETED SUCCESS
  check_run contract COMPLETED SUCCESS; } | rollup >"$FIX/checks.json"
run 7 --repo "$R"
landed 'classic-only required check, green'

reset_case
echo '[]' >"$FIX/rules.json"; rollup </dev/null >"$FIX/checks.json"; echo '{"workflow_runs":[]}' >"$FIX/runs.json"
run 7 --repo "$R" --wait 0 --allow-no-checks
landed 'no checks, --allow-no-checks'

# The default PR is the current branch's, found by name.
reset_case; echo '[{"number": 7, "state": "OPEN"}]' >"$FIX/list.json"; export STUB_GIT_BRANCH=pr-land
run
landed 'no PR or repo given: found by branch'
check 'no PR given: never asked gh pr view without a number' bash -c '! grep -q -x -F "pr view --repo $2" "$1"' _ "$GH_LOG" "$R"

# PLANTED NEGATIVE (2026-11-30): in a fork checkout with an `upstream` remote and no gh default,
# gh's own guess is the upstream. The repo comes from origin, so the PR is found where it is.
reset_case; echo '[{"number": 7, "state": "OPEN"}]' >"$FIX/list.json"; export STUB_GIT_BRANCH=pr-land STUB_GH_GUESS=Upstream-Org/hov-stack
run
landed 'no repo given in a fork checkout: found in origin, not the upstream'
check 'fork checkout: never asked the upstream' bash -c '! grep -q -F "Upstream-Org/hov-stack" "$1"' _ "$GH_LOG"
check 'fork checkout: the PR lookup named origin' grep -q -F "pr list --repo $R --head pr-land --state all --json number,state --jq" "$GH_LOG"
unset STUB_GH_GUESS

# A rounds record names the head its round reviewed on line 2 (#1531). Helpers: clean_at writes a
# clean record for one head; commit prints one entry of GitHub's PR commit list (sha, parents).
clean_at() { printf '1795000000\t0\t0\nhead\t%s\nverdict\tSHIP\n' "$1" >"$FIX/rounds/StartupBros-com-hov-stack-7.last"; }
commit() {
  local sha=$1; shift
  jq -nc --arg s "$sha" '{sha: $s, parents: [$ARGS.positional[] | {sha: .}],
    commit: {committer: {date: "2026-11-19T12:00:00Z"}}}' --args "$@"
}
pr_commits() { jq -s . >"$FIX/commits.json"; }
# compare_at <sha> [hunk header] [extra added line] [binary blob]: GitHub's compare of the PR at
# <sha> against the base tip: one text file (positions and context vary with the base) and one
# binary file, which has no patch.
compare_at() {
  jq -n --arg hh "${2:-@@ -1,2 +1,3 @@}" --arg extra "${3:-}" --arg blob "${4:-b10b}" '{files: [
    {filename: "scripts/x.sh", status: "modified", sha: "5e5e",
     patch: ($hh + "\n a\n+b\n c" + (if $extra == "" then "" else "\n+" + $extra end))},
    {filename: "docs/x.png", status: "modified", sha: $blob}]}' >"$FIX/compare-$1.json"
}

# Pro round due (.github/) and finished clean at this exact head: no commit list read.
reset_case; echo '[{"filename":".github/workflows/ci.yml"}]' >"$FIX/files.json"
clean_at "$H"
run 7 --repo "$R"
landed 'Pro due, last round clean'
check 'clean at this head: says so' has "$ERR" 'left 0 open P0/P1 at this head'
check 'clean at this head: no commit list read' bash -c '! grep -q -F "pulls/7/commits" "$1"' _ "$GH_LOG"

# #1531: a clean record counts only for the head it reviewed. RV is that head, BX a base commit
# outside the PR, BT the base tip a branch update merges in, FB a commit of some other branch.
# No runtime is installed, so every case the record cannot vouch for ends at the strict path's
# refusal: no merge call.
RV=aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa BX=bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb
BT=cccccccccccccccccccccccccccccccccccccccc FB=dddddddddddddddddddddddddddddddddddddddd
reviewed_case() {   # [p0] [p1]: Pro due by .github/; the round reviewed RV
  reset_case; echo '[{"filename":".github/workflows/ci.yml"}]' >"$FIX/files.json"
  export PRO_GATE_HOME="$FIX/no-runtime"
  if [ "${1:-0}:${2:-0}" = 0:0 ]; then
    clean_at "$RV"
  else
    printf '1795000000\t%s\t%s\nhead\t%s\n' "${1:-0}" "${2:-0}" "$RV" >"$FIX/rounds/StartupBros-com-hov-stack-7.last"
  fi
}
strict_behind() {
  jq '.[1].parameters.strict_required_status_checks_policy = true' "$FIX/rules.json" >"$FIX/r.json" && mv "$FIX/r.json" "$FIX/rules.json"
  jq '.mergeStateStatus = "BEHIND"' "$FIX/pr.json" >"$FIX/p.json" && mv "$FIX/p.json" "$FIX/pr.json"
}

reviewed_case; { commit "$RV" "$BX"; commit "$H" "$RV" "$BT"; } | pr_commits
compare_at "$RV"; compare_at "$H" '@@ -40,2 +44,3 @@'
run 7 --repo "$R"
landed 'clean round, only a base merge since'
check 'base merge since: says so' has "$ERR" 'only merges from main since'
check 'base merge since: both compares against the merged base commit' \
  bash -c 'grep -q -F "compare/$1...$2?" "$3" && grep -q -F "compare/$1...$4?" "$3"' _ "$BT" "$RV" "$GH_LOG" "$H"

# PLANTED NEGATIVE: an empty compare (both sides) is unknown, never "the same change".
reviewed_case; { commit "$RV" "$BX"; commit "$H" "$RV" "$BT"; } | pr_commits
echo '{}' >"$FIX/compare-$RV.json"; echo '{}' >"$FIX/compare-$H.json"
refused 'clean round, compare shows no files' 1 'no usable retained review' 7 --repo "$R"
check 'no files: named' has "$ERR" 'changing no files'
# PLANTED NEGATIVE: a merge of an old base commit (behind the reviewed head's fork point) that
# carries an edit: both compares run against that commit, and the edit still shows.
reviewed_case; { commit "$RV" "$BT"; commit "$H" "$RV" "$BX"; } | pr_commits
compare_at "$RV" '@@ -1,2 +1,3 @@' 'base-commits-between'; compare_at "$H" '@@ -1,2 +1,3 @@' 'base-commits-between'
jq '.files[0].patch += "\n+unreviewed_line=1"' "$FIX/compare-$H.json" >"$FIX/c.json" && mv "$FIX/c.json" "$FIX/compare-$H.json"
refused 'clean round, old base merged with an edit' 1 'no usable retained review' 7 --repo "$R"
check 'old base merge: compared against that commit' grep -q -F "compare/$BX...$H?" "$GH_LOG"

# PLANTED NEGATIVE: a merge from the base that carries an edit of its own (an evil merge, or a
# conflict resolved in the PR's lines) changes what the PR adds.
reviewed_case; { commit "$RV" "$BX"; commit "$H" "$RV" "$BT"; } | pr_commits
compare_at "$RV"; compare_at "$H" '@@ -40,2 +44,4 @@' 'unreviewed_line=1'
refused 'clean round, base merge with an edit of its own' 1 'no usable retained review' 7 --repo "$R"
check 'edit inside a base merge: named' has "$ERR" 'differ from the ones reviewed'
# PLANTED NEGATIVE: a binary file has no patch; its blob must be the reviewed one.
reviewed_case; { commit "$RV" "$BX"; commit "$H" "$RV" "$BT"; } | pr_commits
compare_at "$RV"; compare_at "$H" '' '' 'b10c'
refused 'clean round, binary file changed in a base merge' 1 'no usable retained review' 7 --repo "$R"
# PLANTED NEGATIVE: the compare lists at most 300 files, so a full list cannot vouch.
reviewed_case; { commit "$RV" "$BX"; commit "$H" "$RV" "$BT"; } | pr_commits
compare_at "$RV"; jq -n '{files: [range(300) | {filename: "f\(.)", status: "added", sha: "5e5e", patch: "@@ -0,0 +1 @@\n+x"}]}' >"$FIX/compare-$H.json"
refused 'clean round, 300 files' 1 'no usable retained review' 7 --repo "$R"
check '300 files: named' has "$ERR" '300 or more files'

# PLANTED NEGATIVE (#1531): a commit pushed after the clean round is work the round never saw.
reviewed_case; { commit "$RV" "$BX"; commit "$H" "$RV"; } | pr_commits
refused 'clean round, new commit since' 1 'no usable retained review' 7 --repo "$R"
check 'new commit since: names the unreviewed commit' has "$ERR" "commit ${H:0:12} is not a merge from main"

# PLANTED NEGATIVE: a merge whose second parent is one of the PR's own commits brings in another
# branch's work, not the base's.
reviewed_case; { commit "$RV" "$BX"; commit "$FB" "$BX"; commit "$H" "$RV" "$FB"; } | pr_commits
refused 'clean round, merge of a non-base branch' 1 'no usable retained review' 7 --repo "$R"
check 'non-base merge: named' has "$ERR" 'brings in commits that are not from main'

# PLANTED NEGATIVE: the reviewed head is no longer in the PR (rebased or force-pushed).
reviewed_case; commit "$H" "$BX" | pr_commits
refused 'clean round, reviewed head rebased away' 1 'no usable retained review' 7 --repo "$R"
check 'rebased away: named' has "$ERR" "no longer in the PR's history"

# PLANTED NEGATIVE: GitHub lists at most 250 commits, so a full list cannot vouch.
reviewed_case
jq -n --arg rv "$RV" '[range(249) | tostring | ([range(40 - length)] | map("e") | join("")) + .
  | {sha: ., parents: [{sha: "f"}]}] + [{sha: $rv, parents: [{sha: "f"}]}]' >"$FIX/commits.json"
refused 'clean round, 250 commits' 1 'no usable retained review' 7 --repo "$R"
check '250 commits: named' has "$ERR" '250 or more commits'

# GitHub's commit list can trail a branch update: re-read twice, then the strict path.
reviewed_case; commit "$RV" "$BX" | pr_commits
refused 'clean round, commit list never shows the head' 1 'no usable retained review' 7 --repo "$R"
check 'head missing: re-read twice' test "$(grep -c -F 'pulls/7/commits' "$GH_LOG")" = 3
check 'head missing: named' has "$ERR" 'does not show head'

reviewed_case; printf '1795000000\t0\t0\nhead\t%s\n' "$H" >"$FIX/rounds/StartupBros-com-hov-stack-7.last"
refused 'legacy head without verdict may hide a product choice' 1 'no usable retained review' 7 --repo "$R"
reviewed_case 0 1
mv "$FIX/rounds/StartupBros-com-hov-stack-7.last" "$FIX/rounds/acme-pay-api-7.last"
R=acme/pay_api refused 'underscore repository uses canonical round key' 1 'left 0 open P0 and 1 open P1' 7 --repo acme/pay_api --pro

# A clean record without a head line (written before #1531), or with a malformed one, takes the
# retained-decision path.
reviewed_case; printf '1795000000\t0\t0\n' >"$FIX/rounds/StartupBros-com-hov-stack-7.last"
refused 'clean record without a head' 1 'no usable retained review' 7 --repo "$R"
check 'headless record: says so' has "$ERR" 'recorded no reviewed head'
reviewed_case; printf '1795000000\t0\t0\nhead\tnot-a-sha\n' >"$FIX/rounds/StartupBros-com-hov-stack-7.last"
refused 'clean record with a malformed head' 1 'no usable retained review' 7 --repo "$R"
durable_case; echo '[{"filename":".github/workflows/ci.yml"}]' >"$FIX/files.json"
printf '1795000000\t0\t0\n' >"$FIX/rounds/StartupBros-com-hov-stack-7.last"
run 7 --repo "$R"
landed 'clean record without a head, retained SHIP'
check 'headless record: retained decision read' grep -q -F -- --review-decision "$FIX/pro.calls"

# A strict base and a behind PR: pr-land's own branch update is a merge from the base, so the
# record still vouches for the new head, rechecked right before the merge.
reviewed_case; clean_at "$H"; strict_behind
{ commit "$H" "$BX"; commit "$H2" "$H" "$BT"; } | pr_commits
compare_at "$H"; compare_at "$H2"
run 7 --repo "$R"
landed "clean round, then pr-land's own branch update" "$H2"
check 'branch update: commit list read once, for the new head' test "$(grep -c -F 'pulls/7/commits' "$GH_LOG")" = 1

# PLANTED NEGATIVE: the head that replaces the reviewed one before the merge is not a base merge.
reviewed_case; clean_at "$H"; strict_behind
{ commit "$H" "$BX"; commit "$H2" "$H"; } | pr_commits
run 7 --repo "$R"
check "head past the review before the merge: exit 1 (got $RC; $OUT)" test "$RC" -eq 1
check 'head past the review before the merge: no merge call' test "$(merges)" = 0
check 'head past the review before the merge: named' has "$ERR" "is past the clean round's reviewed head"

# PLANTED NEGATIVE: someone pushes while pr-land waits on CI after the clean record passed. The
# merge is pinned to the head pr-land checked, so nothing merges.
reviewed_case; clean_at "$H"; export STUB_HEAD_MOVED=1
refused 'clean round, head pushed during CI' 2 'head moved' 7 --repo "$R"
check 'head pushed during CI: never merged the new head' test "$(merges_at "$H2")" = 0

# GitHub says BEHIND only at the merge: the branch update is rechecked before the next attempt.
reviewed_case; clean_at "$H"; touch "$FIX/behind"
{ commit "$H" "$BX"; commit "$H2" "$H" "$BT"; } | pr_commits
compare_at "$H"; compare_at "$H2"
run 7 --repo "$R"
check "behind at merge after a clean round: exit 0 (got $RC; $OUT)" test "$RC" -eq 0
check 'behind at merge after a clean round: lands the new head' test "$(merges_at "$H2")" = 1
reviewed_case; clean_at "$H"; touch "$FIX/behind"
{ commit "$H" "$BX"; commit "$H2" "$H"; } | pr_commits
run 7 --repo "$R"
check "behind at merge, then not a base merge: exit 1 (got $RC; $OUT)" test "$RC" -eq 1
check 'behind at merge, then not a base merge: never merged the new head' test "$(merges_at "$H2")" = 0

# Exercise the actual reducer and one-shot peer, stubbing only the model and repository transports.
cat >"$TMP/bin/claude" <<'STUB'
#!/usr/bin/env bash
printf '%s\n' "$*" >> "$FIX/peer.calls"
jq -c --arg conflict "$([ -f "$FIX/conflict" ] && printf yes)" '
  {type:"result",subtype:"success",is_error:false,stop_reason:"tool_use",modelUsage:{"claude-fable-5-2":{}},
   structured_output:(if $conflict=="yes" then .state="product-choice" else . end),result:tojson}' "$FIX/reply.json"
STUB
chmod +x "$TMP/bin/claude"
peer_case() {
  durable_case
  KEY=StartupBros-com-hov-stack-7
  MARKER="pg-run-$KEY-1795000000-77"
  REL="relation:$(printf '%064d' 1)"
  jq --arg rel "$REL" --slurpfile d "$PG_TEST_DECISION" '.base_facts | .target=$d[0].facts.target | .contract=$d[0].facts.contract | .evidence.identity=$rel' \
    "$ROOT/plugins/pro-gate/tests/fixtures/review-decision/v1/corpus.json" >"$FIX/facts.json"
  regenerate_decision
  jq -n --arg head "$H" '{head:$head,state:"complete",checks:[{file:"amount.py",line:"+new",scenario:"two units",observed:"total is doubled"}],findings:[],resolutions:[]}' >"$FIX/reply.json"
}
refund_case() {
  peer_case
  local delivery
  delivery=$(jq -cn --arg rel "$REL" '{state:"known",consecutive:1,condition:{input:"bundle",attachments:"auto",oracle:"gemini",relation:$rel}}')
  ( . "$PRO_GATE_HOME/lib.sh"; pg_attempt_disposition_write github.com StartupBros-com hov-stack 7 "$KEY" "$MARKER" 1795000000 not-submitted proven-no-submit "$delivery" ) || bad 'refund fixture'
}
peer_args=(7 --repo "$R" --pro --review-team 'codex,codex')
peer_case
refused 'missing verdict alone never starts peer' 1 'no proven delivery' "${peer_args[@]}"
check 'no peer on missing evidence' test ! -e "$FIX/peer.calls"
PATH="$TMP/bin" python3 -IB "$FIX/scripts/lib/pr_review_peer.py" --fresh "$PRO_GATE_HOME" "$R" "$M" "$H" codex || bad 'advisory fresh read failed'
refused 'fresh read never substitutes for missing Pro evidence' 1 'no proven delivery' "${peer_args[@]}"
check 'landing discovers the matching pre-push read' has "$ERR" 'review shadow: needs-review; if qualified: eligible'
check 'landing does not dispatch a duplicate fresh read' test "$(wc -l <"$FIX/peer.calls")" = 1
peer_case
parent=aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa
jq --arg h "$parent" '.head=$h | .findings=[{severity:"P1",file:"amount.py",concern:"undercharge",probe:"two units"}]' "$FIX/reply.json" >"$FIX/earlier.json"
cp "$FIX/earlier.json" "$FIX/reply.json"
H="$parent" PATH="$TMP/bin" python3 -IB "$FIX/scripts/lib/pr_review_peer.py" --fresh "$PRO_GATE_HOME" "$R" "$M" "$parent" codex && bad 'earlier P1 was accepted'
refused 'earlier fresh blocker remains visible' 1 'no proven delivery' "${peer_args[@]}"
check 'ancestor-only fresh review triggers comparison' has "$ERR" 'review shadow: open-findings'
STUB_REBASED=1 refused 'rewritten fresh review still cannot grant a merge' 1 'no proven delivery' "${peer_args[@]}"
check 'rebase preserves fresh findings outside ancestry' has "$ERR" 'review shadow: open-findings'
refund_case
refused 'clean peer after proven no-send cannot authorize a merge' 1 'advisory only' "${peer_args[@]}"
check 'one peer across both reads' test "$(wc -l <"$FIX/peer.calls")" = 1
check 'peer verdict explicitly not Pro' has "$OUT" 'not a Pro pass'
check 'reviewer gets an output schema' grep -qF -- '--json-schema' "$FIX/peer.calls"
check 'peer shadow can evaluate the candidate without changing the verdict' has "$ERR" 'review shadow: needs-review; if qualified: eligible'
check 'the advisory reader is not promoted by its own result' has "$OUT" 'no qualified independent reviewer'
refund_case
jq '.findings=[{file:"amount.py",severity:"P1",concern:"drops units",probe:"order two"}]' "$FIX/reply.json" >"$FIX/open.json"
cp "$FIX/open.json" "$FIX/reply.json"
refused 'shadow also sees peer blockers' 1 'open independent findings' "${peer_args[@]}"
check 'peer blocker survives a delivery failure' has "$ERR" 'review shadow: open-findings'
check 'shadow does not launch another reader' test "$(wc -l <"$FIX/peer.calls")" = 1
refund_case
jq --arg b "$H2" '.baseRefOid=$b' "$FIX/pr.json" >"$FIX/initial.json"
cp "$FIX/initial.json" "$FIX/pr.json"
refused 'base moved before retained proof' 1 'advisory only' "${peer_args[@]}"
check 'shadow uses the retained proof base' has "$ERR" 'if qualified: eligible'
refund_case
jq --arg wrong "$H2" '.head=$wrong | .state="product-choice"' "$FIX/reply.json" >"$FIX/wrong.json"
cp "$FIX/wrong.json" "$FIX/reply.json"
refused 'mismatched product choice' 1 'mismatched' "${peer_args[@]}"
check 'wrong-head choice is not a decision' has "$ERR" 'review shadow: unknown-history'
refund_case
export PRO_GATE_REVIEW_RESULT_BINDING_DIR="$FIX/unreadable-store"
touch "$PRO_GATE_REVIEW_RESULT_BINDING_DIR"
refused 'overridden evidence store cannot be read' 1 'advisory only' "${peer_args[@]}"
check 'an unreadable store is not empty' has "$ERR" 'review shadow: unknown-history'
unset PRO_GATE_REVIEW_RESULT_BINDING_DIR
refund_case; touch "$FIX/conflict"
refused 'conflicting structured reply' 1 'conflicting structured review' "${peer_args[@]}"
refused 'a rejected reply is not retried' 1 'no retry' "${peer_args[@]}"
check 'rejected attempt did not dispatch again' test "$(wc -l <"$FIX/peer.calls")" = 1
stock_case() {
  peer_case
  (
    . "$PRO_GATE_HOME/lib.sh"
    local binding rel
    binding=$(jq -cnS --arg cd "$(pg_review_decision_contract_digest)" --arg m "$MARKER" --arg b "$M" --arg h "$H" --arg raw "${REL#relation:}" '
      {charged_spend_epoch:1795000000,contract_digest:$cd,contract_id:"review-decision/v1",contract_version:1,
       evidence:{identity:("full-pr:"+$b+":"+$h),mode:"full-pr",proof:{base_oid:$b,head_oid:$h,endpoint_digest:$raw,raw_patch_digest:$raw,pr_metadata_digest:$raw}},
       marker:$m,record_type:"review-input-binding/v1",record_version:1,repository:{host:"github.com",owner:"StartupBros-com",repo:"hov-stack"},target:{head_oid:$h,kind:"pull-request",pr:7}}')
    pg_review_input_binding_write "$MARKER" "$binding" || exit 1
    pg_attempt_disposition_write github.com StartupBros-com hov-stack 7 "$KEY" "$MARKER" 1795000000 submitted-terminal exact-owned-infrastructure-terminal || exit 1
    rel=$(pg_review_relation_identity "$binding") || exit 1
    mutate_facts ".evidence.identity=\"$rel\""
  ) || bad 'stock fixture'
  jq -cn --arg marker "$MARKER" --argjson stock "$1" '{marker:$marker,stock_reply:$stock,reason:"infra-error",exit:6,outcome:"failed",body_bytes:0}' >"$PRO_GATE_HOME/ledger.jsonl"
}
stock_case true
refused 'bound stock failure gets one advisory review, never a merge' 1 'advisory only' "${peer_args[@]}"
check 'confirmed stock failure starts the peer once' test "$(wc -l <"$FIX/peer.calls")" = 1
stock_case false
refused 'partial review with same exit and proof kind' 1 'no proven delivery' "${peer_args[@]}"
check 'no peer on partial review' test ! -e "$FIX/peer.calls"
notice_row() {
  jq -cn --arg m "$MARKER" "{marker:\$m,reason:\"infra-error\",exit:6,outcome:\"failed\",body_bytes:0,failure_notice:true} | $1" >"$PRO_GATE_HOME/ledger.jsonl"
}
notice_row '.'
refused 'bound failure notice is not a stock reply' 1 'confirmed Gemini failure notice' "${peer_args[@]}"
check 'notice does not spend an advisory read' test ! -e "$FIX/peer.calls"
notice_row '({marker:.marker,outcome:"in-progress"}), .'
refused 'notice after an in-progress row' 1 'confirmed Gemini failure notice' "${peer_args[@]}"
notice_row '({marker:.marker,outcome:"in-progress"}), ({marker:.marker,outcome:"throttle",exit:8}), .'
refused 'a throttled harvest can later confirm a notice' 1 'confirmed Gemini failure notice' "${peer_args[@]}"
notice_row '({marker:.marker,outcome:"in-progress",adapter_output_seen:true}), .'
refused 'a prior partial capture contradicts a later failure notice' 1 'no proven delivery' "${peer_args[@]}"
notice_row '.stock_reply=true'
refused 'conflicting proofs cannot start a peer' 1 'no proven delivery' "${peer_args[@]}"
check 'conflicting proof did not dispatch' test ! -e "$FIX/peer.calls"
notice_row '., (del(.failure_notice) | .stock_reply=true)'
refused 'two conflicting rows for one attempt' 1 'no proven delivery' "${peer_args[@]}"
check 'multiple rows did not dispatch' test ! -e "$FIX/peer.calls"
notice_row '.body_bytes=21'
refused 'body contradicts an empty notice' 1 'no proven delivery' "${peer_args[@]}"
notice_row '.'
mutate_facts '.evidence.identity="relation:0000000000000000000000000000000000000000000000000000000000000002"'
refused 'notice for other evidence does not count' 1 'no proven delivery' "${peer_args[@]}"
refund_case; mutate_facts '.evidence.identity="relation:0000000000000000000000000000000000000000000000000000000000000002"'
refused 'refund for other evidence' 1 'no proven delivery' "${peer_args[@]}"
refund_case; mutate_facts '.governor.granted = false'
refused 'a governor stop never starts a peer' 1 'does not authorize' "${peer_args[@]}"
check 'governor refused before peer' test ! -e "$FIX/peer.calls"
refund_case; export STUB_BASE_MOVED=1
refused 'peer result invalid after base moves' 1 'target changed' "${peer_args[@]}"
refund_case; green | jq '.statusCheckRollup[0].conclusion="FAILURE"' >"$FIX/checks.json"
refused 'peer never waives red CI' 1 'red:' "${peer_args[@]}"
peer_case
printf '1795000000\t0\t1\nhead\t%s\n' "$RV" >"$FIX/rounds/$KEY.last"
{ commit "$RV" "$BX"; commit "$H" "$RV"; } | pr_commits
mkdir -p "$PRO_GATE_HOME/completed"
printf '[P1] amount.py:1 — ignores quantity\nVERDICT: FIX-FIRST\n' >"$PRO_GATE_HOME/completed/$MARKER"
jq -n --arg rv "$RV" --arg m "$MARKER" --arg digest "$(sha256sum "$PRO_GATE_HOME/completed/$MARKER" | cut -d' ' -f1)" \
  '{schema:"review-facts/v1",status:"accepted",pr:7,repository:{host:"github.com",owner:"StartupBros-com",repo:"hov-stack"},selected_marker:$m,
    review:{verdict:"FIX-FIRST",open_p0:0,open_p1:1,reviewed_head:$rv,evidence_mode:"full-pr",canonical_identity:"fixture",artifact_digest:$digest}}' >"$FIX/original.json"
jq '.resolutions=[{index:1,proof:"The quantity now multiplies the price."}]' "$FIX/reply.json" >"$FIX/new.json" && mv "$FIX/new.json" "$FIX/reply.json"
printf '0.0.1\n' >"$PRO_GATE_HOME/VERSION"
refused 'fix verification needs a matching runtime' 1 'runtime version differs' "${peer_args[@]}" --pro-fixed
check 'no fix peer with incompatible runtime' test ! -e "$FIX/peer.calls"
jq -r .version "$ROOT/plugins/pro-gate/.claude-plugin/plugin.json" >"$PRO_GATE_HOME/VERSION"
refused 'fix linked to the original review remains advisory' 1 'advisory only' "${peer_args[@]}" --pro-fixed
check 'independent fix verification ran exactly once' test "$(wc -l <"$FIX/peer.calls")" = 1
check 'resolution explicitly not a Pro pass' has "$OUT" 'not a Pro pass'

# --pro-fixed against the reviewed head (#1531): a later commit is necessary but not sufficient.
reviewed_case 0 1; { commit "$RV" "$BX"; commit "$H" "$RV"; } | pr_commits
refused '--pro-fixed, a commit alone cannot prove a fix' 1 'fix evidence' 7 --repo "$R" --pro-fixed
# PLANTED NEGATIVE: only a base merge after the reviewed head is no fix.
reviewed_case 0 1; { commit "$RV" "$BX"; commit "$H" "$RV" "$BT"; } | pr_commits
refused '--pro-fixed, only a base merge after the reviewed head' 1 'no commit after the head its Pro round reviewed' 7 --repo "$R" --pro-fixed
# PLANTED NEGATIVE: a rebase gives reviewed commits new dates; with the reviewed head gone they
# are not counted as fixes (the date check alone would have landed this).
reviewed_case 0 1; commit "$H" "$BX" | pr_commits
refused '--pro-fixed, reviewed head rebased away' 1 'no longer in its history' 7 --repo "$R" --pro-fixed

# An old timestamp without the reviewed revision is not fix evidence.
reset_case; echo '[{"filename":".github/workflows/ci.yml"}]' >"$FIX/files.json"
printf '1795000000\t0\t1\n' >"$FIX/rounds/StartupBros-com-hov-stack-7.last"
echo '[{"parents":[{}],"commit":{"committer":{"date":"2026-11-18T00:00:00Z"}}},
       {"parents":[{}],"commit":{"committer":{"date":"2026-11-19T12:00:00Z"}}}]' >"$FIX/commits.json"
refused 'a later commit date cannot prove resolution' 1 'no reviewed head' 7 --repo "$R" --pro-fixed
reset_case
refused '--pro-fixed implies review even outside auto-detected paths' 1 'no usable retained review' 7 --repo "$R" --pro-fixed

# #1550: pushed P0/P1 fixes go back through a follow-up review (pro-gate --confirm) instead of
# landing unread. Each record below comes from pro-gate's own writer fed the review's text, so
# pr-land reads exactly what pro-gate writes. RV is the reviewed head, F1 a "fix" that only
# added a comment, F2 the real fix.
PG_LIB="$ROOT/plugins/pro-gate/lib/pro-gate-lib.sh"
PG_CONTRACT_DIGEST=$(sha256sum "$ROOT/plugins/pro-gate/tests/fixtures/review-decision/v1/contract.json" | cut -d' ' -f1)
F1=eeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeee F2=ffffffffffffffffffffffffffffffffffffffff
pg_round() {   # head spend-epoch review-text: write a full-PR round of <head> through pro-gate's writer
  local marker="pg-run-StartupBros-com-hov-stack-7-$2-1"
  printf '%s' "$3" >"$FIX/review-$2.md"
  ( export PRO_GATE_HOME="$FIX/pg"; mkdir -p "$PRO_GATE_HOME"; : >"$PRO_GATE_ROUNDS_DIR/StartupBros-com-hov-stack-7"
    # shellcheck source=plugins/pro-gate/lib/pro-gate-lib.sh
    . "$PG_LIB"
    pg_review_input_binding_write "$marker" "$(jq -cnS --arg cd "$PG_CONTRACT_DIGEST" --arg h "$1" --arg m "$marker" --argjson e "$2" \
      '{charged_spend_epoch:$e,contract_digest:$cd,contract_id:"review-decision/v1",contract_version:1,
        evidence:{identity:"evidence-current",mode:"full-pr",proof:{base_oid:"2222222222222222222222222222222222222222",
          endpoint_digest:"cccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccc",head_oid:$h,
          raw_patch_digest:"dddddddddddddddddddddddddddddddddddddddddddddddddddddddddddddddd"}},
        marker:$m,record_type:"review-input-binding/v1",record_version:1,
        repository:{host:"github.com",owner:"StartupBros-com",repo:"hov-stack"},
        target:{head_oid:$h,kind:"pull-request",pr:7}}')" >/dev/null 2>&1
    pg_round_note_severity StartupBros-com-hov-stack-7 "$FIX/review-$2.md" "$2" "$marker" )
}
pg_streak() (
  export PRO_GATE_HOME="$FIX/pg"
  # shellcheck source=plugins/pro-gate/lib/pro-gate-lib.sh
  . "$PG_LIB"
  pg_round_score StartupBros-com-hov-stack-7
  echo "$PG_ROUND_STREAK"
)
pg_at() { H=$1; echo "$H" >"$FIX/head"; }
T0=$(($(date +%s) - 600))
REVIEW_P1=$'[P1] tools/observe.py:144 - the size guard trusts the archive header\n  Why it\'s a real problem: a crafted archive decompresses past the cap.\nP2: none\nP3: none\n**VERDICT:** FIX-FIRST - one open P1.\n'
REVIEW_STILL=$'[P1] tools/observe.py:144 — STILL-PRESENT: only a comment was added; the read is still unbounded.\n  Why it\'s a real problem: a crafted archive decompresses past the cap.\nP2: none\nP3: none\n**VERDICT:** FIX-FIRST - the earlier P1 is still present.\n'
REVIEW_RESOLVED=$'[P1] tools/observe.py:144 — RESOLVED (tools/observe.py:150 caps each read)\nP2: none\nP3: none\n**VERDICT:** SHIP - the earlier P1 is resolved.\n'

reviewed_case 0 1; { commit "$RV" "$BX"; commit "$F1" "$RV"; commit "$F2" "$F1"; } | pr_commits
pg_round "$RV" "$T0" "$REVIEW_P1"
check 'follow-up: the first review records its P1 at the reviewed head' \
  test "$(cut -f2,3 "$FIX/rounds/StartupBros-com-hov-stack-7.last" | head -1)$(sed -n 2p "$FIX/rounds/StartupBros-com-hov-stack-7.last")" = $'0\t1'"head	$RV"
pg_at "$F1"
refused 'follow-up: a pushed fix before its follow-up review' 1 'left 0 open P0 and 1 open P1' 7 --repo "$R"
check 'follow-up: the refusal names the follow-up review' has "$OUT" 'run the follow-up review (/pro-gate with --confirm'
pg_round "$F1" "$((T0 + 100))" "$REVIEW_STILL"
check 'follow-up: STILL-PRESENT keeps the P1 open at the fix head' \
  test "$(cut -f2,3 "$FIX/rounds/StartupBros-com-hov-stack-7.last" | head -1)$(sed -n 2p "$FIX/rounds/StartupBros-com-hov-stack-7.last")" = $'0\t1'"head	$F1"
refused 'follow-up: STILL-PRESENT does not land' 1 'left 0 open P0 and 1 open P1' 7 --repo "$R"
check 'follow-up: one unshrunk round is not yet churn (a third round is still granted)' test "$(pg_streak)" = 1
pg_at "$F2"
pg_round "$F2" "$((T0 + 200))" "$REVIEW_RESOLVED"
check 'follow-up: RESOLVED clears the record at the real fix' \
  test "$(cut -f2,3 "$FIX/rounds/StartupBros-com-hov-stack-7.last" | head -1)$(sed -n 2p "$FIX/rounds/StartupBros-com-hov-stack-7.last")" = $'0\t0'"head	$F2"
run 7 --repo "$R"
landed 'follow-up: a clean follow-up lands with plain --pro' "$F2"
check 'follow-up: clean at this head' has "$ERR" 'left 0 open P0/P1 at this head'
check 'follow-up: a confirmed fix is a Pro pass' bash -c '[[ "$1" != *"not a Pro pass"* ]]' _ "$OUT"
# Two unshrunk rounds are the churn stop: pro-gate refuses the next round, and the PR stays
# open with the P1 on record. PLANTED NEGATIVE: --pro-fixed cannot wave through a follow-up
# that still reports the P1 at this head.
reviewed_case 0 1; { commit "$RV" "$BX"; commit "$F1" "$RV"; commit "$F2" "$F1"; } | pr_commits
pg_round "$RV" "$T0" "$REVIEW_P1"; pg_round "$F1" "$((T0 + 100))" "$REVIEW_STILL"; pg_round "$F2" "$((T0 + 200))" "$REVIEW_STILL"
pg_at "$F2"
check 'follow-up: two unshrunk rounds are the churn stop' test "$(pg_streak)" = 2
refused 'follow-up: churn stop leaves the PR open' 1 'left 0 open P0 and 1 open P1' 7 --repo "$R"
refused 'follow-up: still present at this head, --pro-fixed' 1 'no commit after the head its Pro round reviewed' 7 --repo "$R" --pro-fixed

# Closing references (#821): read right before the merge, printed, and passed only when a
# body line starting with a closing keyword names each one.
read_before_merge() { [[ "$(grep -B1 -F -- 'pr merge' "$GH_LOG" | head -1)" == *body,closingIssuesReferences* ]]; }
reset_case; closes $'Adds a guard.\n\nCloses #12' "$R#12" >"$FIX/closes.json"
run 7 --repo "$R"
landed 'Closes #12 on its own line'
check 'Closes #12: prints what the merge closes' has "$ERR" "will close: $R#12"
check 'Closes #12: read right before the merge' read_before_merge
reset_case; closes 'closes example-org/widgets#1459' 'example-org/widgets#1459' >"$FIX/closes.json"
run 7 --repo "$R"
landed 'explicit cross-repo closing line, lower-case keyword'
reset_case
closes $'Summary.\n\n- Fixes https://github.com/example-org/widgets/issues/1459\n2. Resolves: #12' \
  'example-org/widgets#1459' "$R#12" >"$FIX/closes.json"
run 7 --repo "$R"
landed 'list-marker lines, an issues URL and a colon'
# Deliberate closes written mid-line, as merged PRs in the fleet write them (#821).
reset_case; closes $'Operator go 2026-11-15. Closes #12.\n\n## papercut: no false failure (Closes #13)' "$R#12" "$R#13" >"$FIX/closes.json"
run 7 --repo "$R"
landed 'capitalized Closes mid-line, after a sentence and in a heading'
reset_case; closes $'Resolves #12, resolves example-org/widgets#1459' "$R#12" 'example-org/widgets#1459' >"$FIX/closes.json"
run 7 --repo "$R"
landed 'one closing line, two keywords'
reset_case; closes "$PROSE_1382" 'example-org/widgets#1459' >"$FIX/closes.json"
run 7 --repo "$R" --allow-prose-closes
landed 'prose close with --allow-prose-closes'
check '--allow-prose-closes: says it closed anyway' has "$ERR" 'example-org/widgets#1459 though no closing-keyword line names it'

# --- Planted negatives: no merge call in any of them.
reset_case
{ check_run 'Trusted syntax and policy' COMPLETED SUCCESS; check_run 'Pinned sources' COMPLETED SUCCESS
  check_run 'lint (optional)' COMPLETED FAILURE Lint; } | rollup >"$FIX/checks.json"
refused 'red check the base does not require' 1 'red: lint (optional) https://' 7 --repo "$R"
reset_case
{ check_run 'Trusted syntax and policy' COMPLETED FAILURE; check_run 'Pinned sources' COMPLETED SUCCESS; } | rollup >"$FIX/checks.json"
refused 'red required check' 1 'red: Trusted syntax and policy' 7 --repo "$R"
reset_case
{ check_run 'Trusted syntax and policy' COMPLETED CANCELLED; check_run 'Pinned sources' COMPLETED SUCCESS; } | rollup >"$FIX/checks.json"
refused 'cancelled required check counts as red' 1 'red: Trusted syntax and policy' 7 --repo "$R"
reset_case
check_run 'Trusted syntax and policy' COMPLETED SUCCESS | rollup >"$FIX/checks.json"
refused 'required check never reported' 2 'pending: checks still pending after 0s' 7 --repo "$R" --wait 0
check 'required check never reported: names it' has "$OUT" 'Pinned sources'
reset_case; export STUB_CLASSIC=file
echo '{"strict": false, "contexts": ["contract"]}' >"$FIX/classic.json"
refused 'classic-only required check missing' 2 'contract' 7 --repo "$R" --wait 0
reset_case; export STUB_CLASSIC=502
refused 'classic protection unreadable (502)' 2 'classic protection for main unreadable' 7 --repo "$R"
# A private repo on a free personal account: GitHub refuses both reads with a 403 naming the
# plan. That is a determinate "no rules"; every other 403 stays unreadable.
reset_case; export STUB_RULES=gated STUB_CLASSIC=gated
run 7 --repo "$R"
landed 'plan-gated 403 on both reads means no required checks'
check 'plan-gated: says why it requires none' has "$ERR" "plan-gated 403"
reset_case; export STUB_RULES=403
refused 'rules 403 without the plan message stays unreadable' 2 'rules for main unreadable' 7 --repo "$R"
check 'rules 403: quotes the error' has "$OUT" 'Resource not accessible by integration'
reset_case; export STUB_CLASSIC=403
refused 'classic 403 without the plan message stays unreadable' 2 'classic protection for main unreadable' 7 --repo "$R"
reset_case; export STUB_RULES=gated STUB_CLASSIC=gated
check_run 'Trusted syntax and policy' COMPLETED FAILURE | rollup >"$FIX/checks.json"
refused 'plan-gated repo: a red check still blocks' 1 'red: Trusted syntax and policy' 7 --repo "$R"
reset_case; export STUB_RULES=gated STUB_CLASSIC=gated
rollup </dev/null >"$FIX/checks.json"; echo '{"workflow_runs":[]}' >"$FIX/runs.json"
refused 'plan-gated repo: no checks still needs --allow-no-checks' 2 'no checks reported' 7 --repo "$R" --wait 0
reset_case
{ check_run 'Trusted syntax and policy' COMPLETED SUCCESS CI 2026-11-19T09:00:00Z
  check_run 'Trusted syntax and policy' QUEUED '' CI
  check_run 'Pinned sources' COMPLETED SUCCESS; } | rollup >"$FIX/checks.json"
refused 'old pass plus a queued re-run' 2 'Trusted syntax and policy' 7 --repo "$R" --wait 0
reset_case
{ check_run 'Trusted syntax and policy' COMPLETED FAILURE CI 2026-11-19T09:00:00Z
  check_run 'Trusted syntax and policy' IN_PROGRESS '' CI
  check_run 'Pinned sources' COMPLETED SUCCESS; } | rollup >"$FIX/checks.json"
refused 'old failure plus a running re-run: pending, not red' 2 'pending:' 7 --repo "$R" --wait 0
reset_case; runs_going >"$FIX/runs.json"
refused 'checks green, a workflow run still going' 2 'workflow runs: Deploy preview' 7 --repo "$R" --wait 0
# A check that registers after the first green read is still caught.
reset_case
{ check_run 'Trusted syntax and policy' COMPLETED SUCCESS; check_run 'Pinned sources' COMPLETED SUCCESS
  check_run 'late gate' COMPLETED FAILURE Late; } | rollup >"$FIX/checks.2.json"
refused 'late red check after one green read' 1 'red: late gate' 7 --repo "$R"
reset_case; export CLAUDE_LOOP_GUARD=1
refused 'CLAUDE_LOOP_GUARD=1' 1 'CLAUDE_LOOP_GUARD=1' 7 --repo "$R"
check 'CLAUDE_LOOP_GUARD=1: zero gh calls' test "$(gh_calls)" = 0
reset_case; echo '[{"filename":".github/workflows/ci.yml"}]' >"$FIX/files.json"
refused 'Pro due, no round finished' 1 'a Pro round is due (.github/)' 7 --repo "$R"
reset_case; echo '[{"filename":"db/migrations/0042_add.sql"}]' >"$FIX/files.json"
refused 'Pro due by a migrations path' 1 'a migrations directory' 7 --repo "$R"
reset_case
refused 'Pro due by --pro' 1 '(--pro)' 7 --repo "$R" --pro
reset_case; echo '[{"filename":".github/workflows/ci.yml"}]' >"$FIX/files.json"
printf '1795000000\t0\t1\n' >"$FIX/rounds/StartupBros-com-hov-stack-7.last"
refused 'Pro left a P1, no --pro-fixed' 1 'left 0 open P0 and 1 open P1' 7 --repo "$R"
# --pro-fixed with nothing newer than the round, or only a base merge newer: refused.
echo '[{"parents":[{}],"commit":{"committer":{"date":"2026-11-18T00:00:00Z"}}},
       {"parents":[{},{}],"commit":{"committer":{"date":"2026-11-19T12:00:00Z"}}}]' >"$FIX/commits.json"
refused '--pro-fixed, only a base merge after the round' 1 'no commit newer than its Pro round' 7 --repo "$R" --pro-fixed
reset_case; echo '[{"filename":".github/x.yml"}]' >"$FIX/files.json"
printf 'garbage\n' >"$FIX/rounds/StartupBros-com-hov-stack-7.last"
refused 'Pro record unreadable' 1 'unreadable' 7 --repo "$R"
reset_case; jq '.isDraft = true' "$FIX/pr.json" >"$FIX/p.json" && mv "$FIX/p.json" "$FIX/pr.json"
refused 'draft PR' 1 'is a draft' 7 --repo "$R"
reset_case; jq '.state = "CLOSED"' "$FIX/pr.json" >"$FIX/p.json" && mv "$FIX/p.json" "$FIX/pr.json"
refused 'closed PR' 1 'is closed' 7 --repo "$R"
reset_case; jq '.mergeable = "CONFLICTING"' "$FIX/checks.json" >"$FIX/c.json" && mv "$FIX/c.json" "$FIX/checks.json"
refused 'conflicting PR' 1 'conflicts with main' 7 --repo "$R"
reset_case; export STUB_HEAD_MOVED=1
refused 'head moved while waiting' 2 'head moved' 7 --repo "$R"
reset_case
echo '[]' >"$FIX/rules.json"; rollup </dev/null >"$FIX/checks.json"; echo '{"workflow_runs":[]}' >"$FIX/runs.json"
refused 'no checks at all, no --allow-no-checks' 2 'no checks reported' 7 --repo "$R" --wait 0
reset_case; echo '[]' >"$FIX/list.json"; export STUB_GIT_BRANCH=pr-land
refused 'branch has no PR' 1 'has no open or merged PR' --repo "$R"
reset_case
run 7 --repo "$R" --wait soon
check 'usage error: exit 64' test "$RC" -eq 64
check 'usage error: no gh calls' test "$(gh_calls)" = 0
reset_case; closes "$PROSE_1382" 'example-org/widgets#1459' >"$FIX/closes.json"
refused 'prose close (#821, first incident)' 1 'would close example-org/widgets#1459, which' 7 --repo "$R"
check 'prose close: names the override' has "$OUT" '--allow-prose-closes'
reset_case; closes $'Outcome.\n\nStill not closed: #439, #63 item 1, and the rest.' "$R#439" "$R#63" >"$FIX/closes.json"
refused 'closing word mid-sentence (#821, second incident)' 1 "would close $R#439, $R#63, which" 7 --repo "$R"
reset_case; closes 'Closes #1459' 'example-org/widgets#1459' >"$FIX/closes.json"
refused 'same number, other repo' 1 'would close example-org/widgets#1459, which' 7 --repo "$R"
# Accidental closes written as merged PRs in the fleet wrote them (#821).
reset_case; closes $'Refs #12\n\n- After the deploy I will close #12 by hand.' "$R#12" >"$FIX/closes.json"
refused 'lower-case close mid-sentence beside a Refs line' 1 "would close $R#12, which" 7 --repo "$R"
reset_case; closes 'Fixes the timeout; the fix example-org/widgets#1459 asked for comes later.' 'example-org/widgets#1459' >"$FIX/closes.json"
refused 'line starts with Fixes but no reference follows it' 1 'would close example-org/widgets#1459, which' 7 --repo "$R"
reset_case
closes $'Closes #12\n\nand the fix example-org/widgets#1459 wants' "$R#12" 'example-org/widgets#1459' >"$FIX/closes.json"
refused 'one named, one in prose' 1 'would close example-org/widgets#1459, which' 7 --repo "$R"
check 'one named, one in prose: names only the prose one' bash -c '[[ "$1" != *"hov-stack#12"* ]]' _ "$OUT"
reset_case; export STUB_CLOSES_FAIL=1
refused 'closing issues unreadable' 2 'closing issues unreadable' 7 --repo "$R"
# The body is re-read before every merge attempt: here it gains a prose close between the
# first attempt (refused as behind) and the second.
reset_case; touch "$FIX/behind"; closes "$PROSE_1382" 'example-org/widgets#1459' >"$FIX/closes.2.json"
run 7 --repo "$R"
check 'prose added before the second attempt: exit 1' test "$RC" -eq 1
check 'prose added before the second attempt: refused on the re-read' has "$OUT" 'would close example-org/widgets#1459'
check 'prose added before the second attempt: new head never merged' test "$(merges_at "$H2")" = 0
check 'prose added before the second attempt: one read per attempt' test "$(reads closes)" = 2

reset_case; export STUB_MERGE_RC=1 STUB_MERGE_STATE=BLOCKED
run 7 --repo "$R"
check 'GitHub refused the merge: exit 1' test "$RC" -eq 1
check 'GitHub refused the merge: says so' has "$OUT" 'blocked: GitHub refused the merge'
check 'GitHub refused the merge: one attempt' test "$(merges)" = 1

# --- Merge freezes (merge-freeze.sh). Another session holds them unless a case says otherwise.
freeze() {   # repo [hold args...]: a freeze held by another session, made with the real script
  CLAUDE_CODE_SESSION_ID=${FREEZE_AS:-other-session} bash "$TMP/merge-freeze.sh" hold --repo "$1" \
    --minutes 30 --reason 'deploying the router' "${@:2}" >/dev/null 2>&1 || bad "freeze: hold on $1 failed"
}
frozen_file() { printf '%s/%s.json' "$FIX/freeze" "$(printf '%s' "$1" | tr 'A-Z/' 'a-z_')"; }
reset_case; freeze startupbros-com/HOV-STACK
refused 'another session holds a freeze' 2 'frozen until' 7 --repo "$R" --wait 0
check 'freeze: names the holder' has "$OUT" 'by other-session'
check 'freeze: names the reason' has "$OUT" 'deploying the router'
check 'freeze: says it is pending' has "$OUT" 'pending: '
reset_case; freeze example-org/hov-stack
run 7 --repo "$R"
landed 'a freeze on another repository does not hold this one'
reset_case; freeze "$R"
jq '.until = (now | floor) - 60' "$(frozen_file "$R")" >"$FIX/f.json" && mv "$FIX/f.json" "$(frozen_file "$R")"
run 7 --repo "$R"
landed 'an ended freeze does not hold'
check 'ended freeze: says it ignored it' has "$ERR" 'ignoring the freeze'
reset_case; freeze "$R" --allow-pr 7
run 7 --repo "$R"
landed 'the freeze allows this PR'
reset_case; freeze "$R" --allow-pr 8
refused 'the freeze allows another PR, not this one' 2 'frozen until' 7 --repo "$R" --wait 0
reset_case; FREEZE_AS=pr-land-test-self freeze "$R"
run 7 --repo "$R"
landed "the holder's own merge goes through its freeze"
reset_case; freeze "$R"; export STUB_THAW_AFTER=2
run 7 --repo "$R"
landed 'a freeze that ends inside --wait'
check 'freeze ended: said it was waiting' has "$ERR" 'waiting up to 3600s for a merge freeze to end'
check 'freeze ended: checks re-read after the wait' test "$(reads checks)" = 4
reset_case; mkdir -p "$FIX/freeze"; echo 'not json' >"$(frozen_file "$R")"
refused 'a freeze file that does not parse holds the merge' 2 'does not parse' 7 --repo "$R"
check 'unparseable freeze: says how to clear it' has "$OUT" 'release --repo startupbros-com/hov-stack --force'

historical_router_case() {
  reset_case
  export R=StartupBros-com/hov-router P=1060 H=fc70f3b3f9b37929739bce780b35cf213f90a34a
  echo "$H" >"$FIX/head"
  echo 6370cc6a40147a5e7a7af23e44886e7988373b53 >"$FIX/base"
  echo '[{"filename":".github/workflows/ci.yml"}]' >"$FIX/files.json"
}

# The shipped policy must no longer grant the completed PR its former exception.
# reset_case copies the real production policy; no test grant is installed here.
historical_router_case
check 'production policy has no active substitutions' jq -e '.version == 1 and .substitutions == []' "$TMP/pr-land-review-substitutions.json"
refused 'retired grant: historical tuple still requires Pro' 1 'no usable retained review' "$P" --repo "$R"
check 'retired grant: no CE decision reported' test "${OUT#*operator-approved CE substitution}" = "$OUT"
historical_router_case
printf '1795000000\t0\t0\nhead\t%s\nverdict\tSHIP\n' "$H" >"$FIX/rounds/StartupBros-com-hov-router-1060.last"
run "$P" --repo "$R" --no-closeout
landed 'retired grant: historical tuple may use normal completed Pro'
check 'retired grant: normal Pro decision used' has "$ERR" 'last completed round left 0 open P0/P1'
check 'retired grant: normal Pro does not report CE' test "${OUT#*operator-approved CE substitution}" = "$OUT"

# Exercise future explicitly approved entries without keeping one in live policy.
substitution_case() {
  historical_router_case
  cp "$ROOT/tests/fixtures/pr-land-review-substitutions.json" "$TMP/pr-land-review-substitutions.json"
}
substitution_case; run "$P" --repo "$R" --no-closeout
landed 'approved CE substitution'
check 'substitution: named honestly' has "$OUT" 'operator-approved CE substitution; not a Pro pass'
check 'substitution: did not manufacture a Pro record' test ! -e "$FIX/rounds/StartupBros-com-hov-router-1060.last"
substitution_case; export P=1061
refused 'substitution: wrong PR' 1 'no usable retained review' "$P" --repo "$R"
substitution_case; export R=example-org/hov-router
refused 'substitution: wrong repo' 1 'no usable retained review' "$P" --repo "$R"
substitution_case; echo "$H2" >"$FIX/head"
refused 'substitution: wrong head' 1 'no usable retained review' "$P" --repo "$R"
substitution_case; echo "$H2" >"$FIX/base"
refused 'substitution: wrong base without Pro' 1 'no usable retained review' "$P" --repo "$R"
substitution_case; echo "$H2" >"$FIX/base"
printf '1795000000\t0\t0\nhead\t%s\nverdict\tSHIP\n' "$H" >"$FIX/rounds/StartupBros-com-hov-router-1060.last"
run "$P" --repo "$R" --no-closeout
landed 'substitution: wrong base falls back to valid Pro'
check 'wrong base: normal Pro decision used' has "$ERR" 'last completed round left 0 open P0/P1'
check 'wrong base: no CE grant reported' bash -c '[[ "$1" != *"operator-approved CE substitution"* ]]' _ "$OUT"
substitution_case; export STUB_BASE_MOVED=1
refused 'substitution: base moved before merge' 1 'substitution identity' "$P" --repo "$R"
substitution_case; export STUB_HEAD_MOVED=1
refused 'substitution: head moved during checks' 2 'head moved' "$P" --repo "$R"
substitution_case; touch "$FIX/behind"; run "$P" --repo "$R"
check 'substitution: branch update refuses' test "$RC" -eq 1
check 'substitution: branch update names invalid identity' has "$OUT" 'substitution identity'
check 'substitution: never merges updated head' test "$(merges_at "$H2")" = 0
substitution_case; rm "$TMP/pr-land-review-substitutions.json"
refused 'substitution: missing table' 1 'no usable retained review' "$P" --repo "$R"
substitution_case; echo '{' >"$TMP/pr-land-review-substitutions.json"
refused 'substitution: malformed table' 1 'substitutions are invalid' "$P" --repo "$R"
substitution_case
jq 'del(.substitutions[0].evidence)' "$TMP/pr-land-review-substitutions.json" >"$FIX/table"
cp "$FIX/table" "$TMP/pr-land-review-substitutions.json"
refused 'substitution: missing evidence' 1 'substitutions are invalid' "$P" --repo "$R"
substitution_case
jq '.substitutions[0].evidence = "https://github.com/"' "$TMP/pr-land-review-substitutions.json" >"$FIX/table"
cp "$FIX/table" "$TMP/pr-land-review-substitutions.json"
refused 'substitution: malformed evidence' 1 'substitutions are invalid' "$P" --repo "$R"
substitution_case
jq 'del(.substitutions[0].authorization)' "$TMP/pr-land-review-substitutions.json" >"$FIX/table"
cp "$FIX/table" "$TMP/pr-land-review-substitutions.json"
refused 'substitution: missing authorization evidence' 1 'substitutions are invalid' "$P" --repo "$R"
substitution_case; check_run 'Trusted syntax and policy' COMPLETED FAILURE | rollup >"$FIX/checks.json"
refused 'substitution: red CI remains red' 1 'red:' "$P" --repo "$R"
substitution_case; check_run 'Trusted syntax and policy' COMPLETED SUCCESS | rollup >"$FIX/checks.json"
refused 'substitution: missing required check' 2 'Pinned sources' "$P" --repo "$R" --wait 0
substitution_case
jq '.[1].parameters.strict_required_status_checks_policy = true' "$FIX/rules.json" >"$FIX/rules.new"
cp "$FIX/rules.new" "$FIX/rules.json"
jq '.mergeStateStatus = "BEHIND"' "$FIX/pr.json" >"$FIX/pr.new"
cp "$FIX/pr.new" "$FIX/pr.json"
refused 'substitution: strict behind branch cannot change grant' 1 'substitution identity' "$P" --repo "$R"
check 'substitution: no implicit branch update' bash -c '! grep -q -F "pr update-branch" "$1"' _ "$GH_LOG"
substitution_case; freeze "$R"
refused 'substitution: freeze still holds' 2 'frozen until' "$P" --repo "$R" --wait 0
substitution_case; export CLAUDE_LOOP_GUARD=1
refused 'substitution: loop still cannot merge' 1 'CLAUDE_LOOP_GUARD=1' "$P" --repo "$R"
substitution_case; closes 'still not closed: #12' "$R#12" >"$FIX/closes.json"
refused 'substitution: prose closing still refused' 1 'would close' "$P" --repo "$R"

substitution_case
jq 'del(.substitutions[0].evidence)' "$TMP/pr-land-review-substitutions.json" >"$FIX/table"
printf '\n{"version":1,"substitutions":[]}\n' >>"$FIX/table"
cp "$FIX/table" "$TMP/pr-land-review-substitutions.json"
refused 'substitution: multiple JSON documents cannot hide invalid decision' 1 'substitutions are invalid' "$P" --repo "$R"
substitution_case
printf '\n{"version":1,"substitutions":[]}\n' >>"$TMP/pr-land-review-substitutions.json"
refused 'substitution: multiple valid JSON documents refused' 1 'substitutions are invalid' "$P" --repo "$R"
substitution_case
jq '.substitutions[0].evidence = "https://github.com/StartupBros-com/hov-router/pull/1060#issuecomment-invalid#issuecomment-123"' "$TMP/pr-land-review-substitutions.json" >"$FIX/table"
cp "$FIX/table" "$TMP/pr-land-review-substitutions.json"
refused 'substitution: evidence has malformed middle' 1 'substitutions are invalid' "$P" --repo "$R"
substitution_case
jq '.substitutions[0].authorization = "https://github.com/StartupBros-com/hov-router/issues/invalid/issues/1056#issuecomment-123"' "$TMP/pr-land-review-substitutions.json" >"$FIX/table"
cp "$FIX/table" "$TMP/pr-land-review-substitutions.json"
refused 'substitution: authorization has malformed middle' 1 'substitutions are invalid' "$P" --repo "$R"
substitution_case
jq '. + [{type:"merge_queue"}]' "$FIX/rules.json" >"$FIX/rules.new"
cp "$FIX/rules.new" "$FIX/rules.json"
refused 'substitution: merge queue cannot use fresh-read base pin' 1 'CE substitution cannot use a merge queue' "$P" --repo "$R"

printf 'pr-land: %s passed, %s failed\n' "$pass" "$fail"
[ "$fail" -eq 0 ]
