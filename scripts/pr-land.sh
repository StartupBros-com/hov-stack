#!/usr/bin/env bash
# pr-land.sh: land one pull request and come back once.
#
# The Merge-and-end rule (CLAUDE.md) used to be a sequence the model ran by hand: poll
# `gh pr view` / `gh pr checks` with sleeps, merge, poll again for the merge, then run
# wt-done. Each poll woke the model and cost a turn. This script does the waiting outside
# the model. Its stdout is exactly one line, the verdict:
#
#   merged <sha>[ (<note>)]      the PR merged (and, from its worktree, wt-done ran)
#   red: <check> <url>[; ...]    a check failed at the head; nothing merged
#   blocked: <reason>            refused before or at the merge; nothing merged
#   pending: <reason>            still waiting, or a read failed; nothing merged, safe to re-run
#   unconfirmed: <reason>        a merge was requested but did not show as merged yet
#
# After a confirmed merge the verdict also lists links to discussion comments, submitted
# review bodies and inline comments posted after the head commit's committer date (a proxy,
# not the push time). It reports `none` or `unavailable` rather than holding the merge or
# changing its exit status. The links are advisory; comment bodies never reach the verdict.
# Progress and wt-done's own output (its `activation:` lines) go to stderr. Run it in the
# background: the default waits are longer than a foreground shell call may last.
#
# Green means every reported check at the exact head passed (SUCCESS, SKIPPED or NEUTRAL),
# every check the base branch requires (rulesets and classic protection, unioned) is among
# them, and every workflow run at that head has completed, on two reads in a row. A red
# check blocks whether or not the base requires it.
#
# Its wait-and-merge core is marketplace-repin-merge.sh's, without that script's bot-repin
# identity checks.
#
# A reviewed operator decision in pr-land-review-substitutions.json can substitute
# CE for one exact repo/PR/head/base; it never counts as a Pro pass or skips other
# checks. There is no command-line or environment switch for granting exceptions.
# Otherwise it refuses when a Pro round is due and has not finished clean. A round is due
# when the diff touches .github/ or a migrations directory, or when --pro says so (billing,
# auth, real money or user data: paths alone cannot show those). An expired rounds record
# uses the runtime's retained decision with fresh proof, never a new review or fabricated
# record; that proof binds the local tip, so a PR worktree left behind by a branch update is
# fast-forwarded to the head first (#1552), and any other checkout is refused. Otherwise the record must show 0 open P0 and 0 open P1 for the head it reviewed
# (its line 2, #1531): every commit since that head must be a merge from the base branch, and
# the lines the PR adds and removes must be the ones reviewed, rechecked before each merge
# attempt. A clean record without a head, or one with changes the round never saw, takes the
# retained-decision path instead. --review-team AUTHOR,READER names the two model families
# already involved. Only a proven delivery loss with a fresh grant can start a fallback.
# Pushed P0/P1 fixes clear only through a follow-up review (pro-gate --confirm, #1550), whose
# clean record at the fixed head lands as above.
# --pro-fixed needs a reviewed ancestor, counterexample results and independent verification.
# Both peer paths are advisory: neither authorizes merging or writes a Pro result.
# With --review-team, compare peer evidence against the candidate in stderr only.
# PR_LAND_REVIEW_SHADOW=1 also compares ordinary Pro decisions (extra local history read).
# Neither the diagnostic nor an error collecting it supplies merge authority.
# It also refuses under CLAUDE_LOOP_GUARD=1: loop-guard fences `gh pr merge` by its command
# text, which it cannot see inside this script.
#
# Right before each merge attempt it reads the PR body and the issues GitHub will close
# (closingIssuesReferences), prints them, and refuses when one of them is not named on a
# closing line: a body line that starts with close, fix or resolve (or a variant, in any case,
# after an optional list marker) followed by a reference, or that has a capitalized Closes,
# Fixes or Resolves right before one ("Operator go. Closes #12."). GitHub also reads the
# lower-case words mid-sentence: "the fix owner/repo#N asks for" and "still not closed: #439"
# each closed an issue nobody meant to close (#821). A failed read refuses too.
#
# Then it asks merge-freeze.sh whether another session holds a merge freeze on the repository
# (a deploy or a release that needs the base to stand still). While one is active it waits for
# the freeze to end, up to --wait, and re-reads the checks before merging; past that it exits
# pending, naming the holder, the end time and the reason. A PR the freeze allows, or one run by
# the freeze's own holder, merges through it. A freeze file that does not parse holds the merge.
#
# Usage: pr-land.sh --review-only AUTHOR
#   Advisory pre-push review. Sends the committed diff from the origin default branch's
#   merge base to the configured independent model. No GitHub call, merge or Pro grant.
#   Commit changes first; do not send secrets or code not approved for that provider.
#   AUTHOR is the author family (claude, codex, gemini or grok), not a model override.
#   Exit 0: complete without open blockers; 1: blocked or unavailable; 64: usage.
# Usage: pr-land.sh [<pr>] [--repo OWNER/NAME] [--pro] [--pro-fixed] [--review-team AUTHOR,READER] [--wait SECONDS]
#                   [--queue-wait SECONDS] [--updates N] [--no-closeout] [--allow-no-checks]
#                   [--allow-prose-closes]
#   <pr>               PR number (default: the open, else merged, PR of the current branch)
#   --repo             default: the current checkout's GitHub repo: the gh default if one is
#                      set, else origin (never an `upstream` remote gh might guess)
#   --pro              a Pro round is due for a reason the paths cannot show
#   --review-team A,R  author and fresh reader families (claude, codex, gemini or grok); implies --pro
#   --pro-fixed        P0/P1 fixes pushed; include --review-team and one trailer per blocker:
#                      Review-test: <case> | before: <failure> | after: <result>
#   --wait N           wait up to N seconds for the checks (default 3600)
#   --queue-wait N     wait up to N seconds for a merge queue to land the PR (default 3600)
#   --updates N        branch updates allowed when the base requires up-to-date branches (default 2)
#   --no-closeout      do not run wt-done after the merge
#   --allow-no-checks  merge even when no check reports and the base requires none
#   --allow-prose-closes  merge even when an issue it closes is not on a closing-keyword line
#                      (a deliberate close written mid-sentence, or one linked in the sidebar)
# Exit: 0 merged; 1 red or blocked; 2 pending; 3 unconfirmed; 4 merged but wt-done failed;
# 64 usage
set -euo pipefail
POLL=${PR_LAND_POLL_SECONDS:-30}
HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
WT_DONE=${PR_LAND_WT_DONE:-$HERE/wt-done.sh}
FREEZE=${PR_LAND_MERGE_FREEZE:-$HERE/merge-freeze.sh}
say() { printf 'pr-land: %s\n' "$1" >&2; }
finish() { local rc=$1; shift; printf '%s\n' "$*"; exit "$rc"; }
refuse() {
  if [ "${SHADOW_DUE:-0}" = 1 ]; then review_shadow blocked; fi
  finish 1 "blocked: $1"
}
retry() { finish 2 "pending: $1"; }
unconfirmed() { finish 3 "unconfirmed: $1"; }
usage() {
  say 'usage: pr-land.sh --review-only AUTHOR (advisory; committed changes only)'
  say 'usage: pr-land.sh [<pr>] [--repo OWNER/NAME] [--pro] [--pro-fixed] [--review-team AUTHOR,READER] [--wait S] [--queue-wait S] [--updates N] [--no-closeout] [--allow-no-checks] [--allow-prose-closes]'
  exit 64
}

SHADOW_DUE=0
# Explicit pre-push read, never a landing attempt. No PR or Pro runtime is needed.
if [ "${1:-}" = --review-only ]; then
  [ "$#" = 2 ] && [[ "$2" =~ ^(claude|codex|gemini|grok)$ ]] || usage
  # shellcheck source=SCRIPTDIR/lib/gh-repo-helpers.sh
  . "$HERE/lib/gh-repo-helpers.sh" || refuse 'cannot load repository helpers'
  slug=$(owner_repo_of .)
  [[ "$slug" =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ ]] || refuse 'cannot identify origin'
  base_ref=$(git symbolic-ref --quiet refs/remotes/origin/HEAD) || {
    case $(def_of .) in
      main) base_ref=refs/remotes/origin/main ;;
      master) base_ref=refs/remotes/origin/master ;;
      *) refuse 'cannot determine origin default branch; no review started' ;;
    esac
  }
  [[ "$base_ref" == refs/remotes/origin/* ]] || refuse 'invalid default branch'
  base=$(git rev-parse --verify "$base_ref^{commit}") || refuse 'fetch the default branch first'
  head=$(git rev-parse --verify 'HEAD^{commit}') || refuse 'commit the candidate first'
  if result=$(python3 -IB "$HERE/lib/pr_review_peer.py" --fresh "${PRO_GATE_HOME:-$HOME/.pro-review-daemon}" "$slug" "$base" "$head" "$2"); then
    [ "$(git rev-parse --verify "$base_ref^{commit}")" = "$base" ] || refuse 'base changed during review'
    finish 0 "$result"
  else
    refuse "${result:-fresh review unavailable}"
  fi
fi
TEAM="" PEER_DIGEST="" PEER_MODE="" PEER_BASE=""
PR="" REPO="" PRO=0 PRO_FIXED=0 WAIT=3600 QUEUE_WAIT=3600 MAX_UPDATES=2 CLOSEOUT=1 ALLOW_NO_CHECKS=0 ALLOW_PROSE=0
while [ "$#" -gt 0 ]; do
  case "$1" in
    --repo) [[ "${2:-}" =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ ]] || usage; REPO=$2; shift 2 ;;
    --pro) PRO=1; shift ;;
    --pro-fixed) PRO=1; PRO_FIXED=1; shift ;;
    --review-team)
      [[ "${2:-}" =~ ^(claude|codex|gemini|grok),(claude|codex|gemini|grok)$ ]] || usage
      TEAM=$2; PRO=1; shift 2 ;;
    --wait) [[ "${2:-}" =~ ^[0-9]+$ ]] || usage; WAIT=$2; shift 2 ;;
    --queue-wait) [[ "${2:-}" =~ ^[0-9]+$ ]] || usage; QUEUE_WAIT=$2; shift 2 ;;
    --updates) [[ "${2:-}" =~ ^[0-9]+$ ]] || usage; MAX_UPDATES=$2; shift 2 ;;
    --no-closeout) CLOSEOUT=0; shift ;;
    --allow-no-checks) ALLOW_NO_CHECKS=1; shift ;;
    --allow-prose-closes) ALLOW_PROSE=1; shift ;;
    -h|--help) usage ;;
    *) [[ "$1" =~ ^[1-9][0-9]*$ ]] && [ -z "$PR" ] || usage; PR=$1; shift ;;
  esac
done
[ "${CLAUDE_LOOP_GUARD:-}" != 1 ] \
  || refuse 'CLAUDE_LOOP_GUARD=1: an autonomous loop run may not merge; leave the PR open for the operator'
S=$(mktemp -d "${TMPDIR:-/tmp}/pr-land.XXXXXX") || exit 2
trap 'rm -rf "$S"' EXIT

if [ -z "$REPO" ]; then
  # origin, not gh's own guess, which in a fork checkout can be the upstream (gh-repo-helpers.sh).
  # shellcheck source=SCRIPTDIR/lib/gh-repo-helpers.sh
  . "$HERE/lib/gh-repo-helpers.sh" || refuse "cannot load $HERE/lib/gh-repo-helpers.sh"
  REPO=$(gh_repo_slug) \
    || refuse 'no --repo given and the current directory is not a GitHub checkout'
fi
if [ -z "$PR" ]; then
  # `gh pr view --repo X` needs an explicit PR, so look the branch up instead.
  BR=$(git rev-parse --abbrev-ref HEAD 2>/dev/null) || refuse 'no PR number given and no git branch here'
  PR=$(gh pr list --repo "$REPO" --head "$BR" --state all --json number,state \
    --jq '(map(select(.state == "OPEN")) + map(select(.state == "MERGED"))) | .[0].number // empty') \
    || retry "looking up the PR for branch $BR failed"
  [ -n "$PR" ] || refuse "branch $BR has no open or merged PR in $REPO; open one with gh pr create"
fi

# 1. The PR itself.
gh pr view "$PR" --repo "$REPO" --json state,isDraft,baseRefName,headRefName,headRefOid,mergeStateStatus,mergeCommit,isCrossRepository,baseRefOid \
  >"$S/pr.json" || retry "PR #$PR read failed"
STATE=$(jq -r .state "$S/pr.json") BASE=$(jq -r .baseRefName "$S/pr.json")
HEAD_BRANCH=$(jq -r .headRefName "$S/pr.json") HEAD=$(jq -r .headRefOid "$S/pr.json")
# Anything but a plain false (a fork's head, or a field gh did not return) counts as a fork.
CROSS_REPO=$(jq -r 'if .isCrossRepository == false then "false" else "true" end' "$S/pr.json")
MERGED="" NOTE="" UPDATES=0

# PR #N's own worktree: its head branch checked out, origin at $REPO, and the head branch in
# $REPO itself. pr-land moves a local tip only there, never in another checkout: from main, a
# fast-forward would move main to the PR, and a fork's head branch is often named main too.
in_pr_worktree() {
  local cur origin
  [ "$CROSS_REPO" = false ] || return 1
  cur=$(git rev-parse --abbrev-ref HEAD 2>/dev/null || true)
  origin=$(git remote get-url origin 2>/dev/null || true)
  [ "$cur" = "$HEAD_BRANCH" ] && [[ "$origin" == *"$REPO" || "$origin" == *"$REPO.git" ]]
}
# Fast-forward the local tip to $HEAD, the head GitHub reports: the branch moves on GitHub when
# pr-land updates it from the base (#1552) or a base merge is pushed from elsewhere. Exit 2: the
# fetch failed or did not bring $HEAD (GitHub's refs/pull/N/head can trail the head it reports
# for a moment); 1: no fast-forward (local commits not on the PR, or local changes in its way);
# 3: the tip is past $HEAD ("already up to date" on a tip ahead of it exits 0 too).
ff_to_pr_head() {
  git fetch -q origin "refs/pull/$PR/head" >&2 || return 2
  git cat-file -e "$HEAD^{commit}" 2>/dev/null || return 2
  git merge -q --ff-only --no-autostash --no-overwrite-ignore "$HEAD" >&2 || return 1
  [ "$(git rev-parse HEAD)" = "$HEAD" ] || return 3
}

closeout() {
  # wt-done only from the PR's own worktree: it closes out the branch it is run on.
  if [ "$CLOSEOUT" = 0 ]; then say 'closeout skipped (--no-closeout)'; return 0; fi
  if ! in_pr_worktree; then
    say "closeout skipped: not run from PR #$PR's worktree (branch $HEAD_BRANCH); run wt-done there"
    return 0
  fi
  # wt-done proves "merged this exact tip" only once the local tip is the head that merged; a tip
  # past it holds commits the merge does not, so wt-done is not run on it.
  if [ "$(git rev-parse HEAD)" != "$HEAD" ]; then
    local ff=0
    ff_to_pr_head || ff=$?
    case "$ff" in
      0) ;;
      3) say "closeout: the local tip is past PR #$PR's merged head ${HEAD:0:12} (commits the merge does not hold); wt-done not run"; return 1 ;;
      *) say "closeout: the local tip is not PR #$PR's merged head ${HEAD:0:12} and cannot fast-forward to it"; return 1 ;;
    esac
  fi
  DRY_RUN=0 "$WT_DONE" >&2
}
# Only after GitHub confirms the merge. The head committer date is a proxy, not push time.
comment_links() {
  local cutoff endpoint kind
  cutoff=$(gh api "repos/$REPO/commits/$HEAD" --jq '.commit.committer.date') || return 1
  # gh --paginate streams successive page arrays; jq consumes every page before deduplication.
  for kind in issuecomment pullrequestreview discussion_r; do
    case "$kind" in
      issuecomment) endpoint="issues/$PR/comments" ;;
      pullrequestreview) endpoint="pulls/$PR/reviews" ;;
      discussion_r) endpoint="pulls/$PR/comments" ;;
    esac
    gh api --paginate "repos/$REPO/$endpoint?per_page=100" |
      jq -r --arg kind "$kind" --arg cutoff "$cutoff" --arg url "https://github.com/$REPO/pull/$PR" '
        ($cutoff | fromdateiso8601) as $since | .[]
        | if $kind == "pullrequestreview" then select(.state != "PENDING" and .submitted_at and ((.body // "") | test("\\S"))) | .submitted_at as $t | {id, t:$t}
          else {id, t:.created_at} end
        | select((.t | fromdateiso8601) > $since) | select(.id | type == "number")
        | "\($url)#\($kind)\(if $kind == "discussion_r" then "" else "-" end)\(.id)"' || return 1
  done
}
land_done() {
  local rc=0 tail=""
  [ -z "$NOTE" ] || tail=" ($NOTE)"
  local links
  if links=$(comment_links | jq -Rs 'split("\n") | map(select(length > 0)) | unique | join(" ")' -r); then
    links=${links:-none}
  else
    links=unavailable
  fi
  tail+="; comments after head commit date (push-time proxy): $links"
  closeout || rc=$?
  [ "$rc" = 0 ] || finish 4 "merged $MERGED$tail; wt-done failed, exit $rc"
  finish 0 "merged $MERGED$tail"
}

case "$STATE" in
  MERGED) MERGED=$(jq -r '.mergeCommit.oid // ""' "$S/pr.json")
          [ -n "$MERGED" ] || retry "PR #$PR reads merged but has no merge commit yet"
          say "PR #$PR is already merged"; land_done ;;
  CLOSED) refuse "PR #$PR is closed" ;;
esac
[ "$(jq -r .isDraft "$S/pr.json")" = false ] || refuse "PR #$PR is a draft; mark it ready (gh pr ready $PR) first"
[[ "$HEAD" =~ ^[0-9a-f]{40}$ ]] || retry 'PR head unreadable'

# Operator decisions live beside this reviewed script, never in a caller-selected
# file or a Pro record. Adding a decision requires the operator's approval; PR
# text is evidence, not authority. Missing entries retain the normal Pro gate.
SUBSTITUTION=0
select_substitution() {
  local table="$HERE/pr-land-review-substitutions.json"
  [ -f "$table" ] || return 1
  # Read the policy once: jq -e alone accepts a valid final document after an invalid one.
  jq -ces 'if length == 1 then .[0] else error("expected one JSON document") end' "$table" >"$S/substitutions.json" \
    || refuse 'review substitutions are invalid; no substitution granted'
  jq -e '
    .version == 1 and (.substitutions | type == "array") and
    all(.substitutions[]; . as $entry |
      (.repo | type == "string" and test("^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")) and
      (.pr | type == "number" and . > 0 and . == floor) and
      (.head | type == "string" and test("^[0-9a-f]{40}$")) and
      (.base | type == "string" and test("^[0-9a-f]{40}$")) and
      .decision == "operator-approved-ce-substitution" and
      .review == "ce-code-review" and .resolution == "findings-fixed" and
      (.reason | type == "string" and length > 0) and
      (.evidence | type == "string" and
        startswith("https://github.com/" + $entry.repo + "/pull/" + ($entry.pr | tostring) + "#issuecomment-") and
        (ltrimstr("https://github.com/" + $entry.repo + "/pull/" + ($entry.pr | tostring) + "#issuecomment-") | test("^[0-9]+$"))) and
      (.authorization | type == "string" and
        startswith("https://github.com/" + $entry.repo + "/issues/") and
        (ltrimstr("https://github.com/" + $entry.repo + "/issues/") | test("^[0-9]+#issuecomment-[0-9]+$")))) and
    (.substitutions | group_by([.repo,.pr,.head,.base]) | all(length == 1))
  ' "$S/substitutions.json" >/dev/null || refuse 'review substitutions are invalid; no substitution granted'
  jq -e --arg repo "$REPO" --argjson pr "$PR" --arg head "$HEAD" '
    any(.substitutions[]; .repo == $repo and .pr == $pr and .head == $head)
  ' "$S/substitutions.json" >/dev/null || return 1
  gh pr view "$PR" --repo "$REPO" --json headRefOid,baseRefOid >"$S/identity.json" \
    || retry 'review substitution identity could not be read; nothing merged'
  jq -e 'all(.headRefOid,.baseRefOid; type == "string" and test("^[0-9a-f]{40}$"))' "$S/identity.json" >/dev/null \
    || retry 'review substitution identity is unreadable; nothing merged'
  jq -ce --arg repo "$REPO" --argjson pr "$PR" --arg head "$HEAD" --slurpfile identity "$S/identity.json" '
    [.substitutions[] | select(.repo == $repo and .pr == $pr and .head == $head
      and .head == $identity[0].headRefOid and .base == $identity[0].baseRefOid)]
    | if length == 1 then .[0] else empty end
  ' "$S/substitutions.json" >"$S/substitution.json"
}
check_substitution_identity() {
  [ "$SUBSTITUTION" = 1 ] || return 0
  gh pr view "$PR" --repo "$REPO" --json headRefOid,baseRefOid >"$S/identity.json" \
    || retry 'review substitution identity could not be read; nothing merged'
  jq -e --arg head "$HEAD" --slurpfile decision "$S/substitution.json" '
    .headRefOid == $head and .headRefOid == $decision[0].head and .baseRefOid == $decision[0].base
  ' "$S/identity.json" >/dev/null || refuse 'review substitution identity no longer matches the approved head and base; nothing merged'
}

# An expired round-budget summary is not a missing review. Recover only through
# the runtime's no-spend proof/decision API; never rebuild its records or dispatch
# an effect. Recheck after CI/freezes, immediately before each merge attempt.
DURABLE_REVIEW=0 PROOF_SEQ=0 RETAINED_HINT=""
RUNTIME="${PRO_GATE_HOME:-$HOME/.pro-review-daemon}"
ROUND_KEY="${REPO/\//-}-$PR"
ROUND_KEY=${ROUND_KEY//_/-}

# Compare the candidate-bound policy with the live verdict. Never dispatch a review,
# write evidence or use a shadow result as the exit status of the live gate.
review_history() (
  local candidates markers marker PRO_GATE_HOME="$RUNTIME"
  # shellcheck source=/dev/null
  source "$HERE/../plugins/pro-gate/lib/pro-gate-lib.sh" || return 1
  if [ ! -e "$(pg_completed_dir)" ] && [ ! -e "$(pg_review_result_binding_dir)" ] &&
      [ ! -e "$RUNTIME/pending" ] && [ ! -e "$RUNTIME/recovered" ]; then
    [ ! -e "$REC" ] && [ ! -L "$REC" ]; return
  fi
  candidates=$(pg_review_facts_candidates github.com "${REPO%/*}" "${REPO#*/}" "$PR") || return 1
  markers=$(jq -r 'if type=="array" and all(.[]; .conflict==false and .canonical_identity!=null)
    then .[].marker else error("unknown review history") end' <<<"$candidates") || return 1
  if [ -z "$markers" ]; then [ ! -e "$REC" ] && [ ! -L "$REC" ]; return; fi
  while IFS= read -r marker; do
    pg_review_accepted_artifact_read "$marker" || return 1
  done <<<"$markers"
)
review_shadow() (
  local base result
  local identity="$S/pr.json"
  if [ -f "$S/review-identity.json" ]; then identity="$S/review-identity.json"
  elif [ -f "$S/fix-target.json" ]; then identity="$S/fix-target.json"; fi
  base=$(jq -er --arg head "$HEAD" 'select(.headRefOid==$head) | .baseRefOid' "$identity") || base=''
  if ! result=$(review_history | python3 -IB "$HERE/lib/pr_review_decision.py" "$RUNTIME" "$REPO" "$PR" \
      "$base" "$HEAD" "${TEAM%,*}" "$1" "$HEAD_BRANCH"); then result=unknown-history; fi
  say "review shadow: $result (not merge authority)"
)

# Read the same canonical ownership snapshot as the reducer. A no-verdict disposition
# alone is ambiguous: the completed text might be a P1 without the final line.
delivery_source() (
  local snapshot marker relation binding ledger
  export PRO_GATE_HOME="$RUNTIME"
  # shellcheck source=/dev/null
  source "$RUNTIME/lib.sh" || return 1
  snapshot=$(pg_attempt_snapshot github.com "${REPO%/*}" "${REPO#*/}" "$PR" "$ROUND_KEY") || return 1
  marker=$(jq -er 'select(.source=="disposition" and .fresh_eligible==true and .terminal.marker==.marker) | .marker' <<<"$snapshot") || return 1
  relation=$(jq -er '.facts.evidence.identity | select(test("^relation:[0-9a-f]{64}$"))' "$1") || return 1
  if [ "$PRO_FIXED" = 1 ]; then
    # The first peer already checked the original loss. A fix must link to its exact receipt.
    printf '%s\n' "$marker"; return
  fi
  if jq -e --arg rel "$relation" '.state=="not-submitted" and .terminal.proof_kind=="proven-no-submit" and
      .terminal.delivery.state=="known" and .terminal.delivery.condition.relation==$rel' <<<"$snapshot" >/dev/null; then
    printf 'not-submitted:%s\n' "$marker"; return
  fi
  jq -e '.state=="submitted-terminal" and .terminal.proof_kind=="exact-owned-infrastructure-terminal"' <<<"$snapshot" >/dev/null || return 1
  binding=$(pg_review_input_binding_read "$marker") || return 1
  [ "$(pg_review_relation_identity "$binding")" = "$relation" ] || return 1
  ledger="${PRO_GATE_LEDGER:-$RUNTIME/ledger.jsonl}"
  # A harvest may follow progress rows. Require a single final result and
  # one unambiguous proof; never infer delivery loss from a missing verdict.
  jq -ner --arg m "$marker" '
    [inputs | select(.marker==$m)] | select(length>0 and all(.[:-1][];
      (.outcome=="in-progress" or (.outcome=="throttle" and .exit==8)) and
      .stock_reply==null and .failure_notice==null and
      (.body_bytes==null or .body_bytes==0) and .adapter_output_seen!=true)) | last |
    select(.reason=="infra-error" and .exit==6 and .outcome=="failed" and .body_bytes==0) |
    if .stock_reply==true and .failure_notice==null then "stock-reply:"+$m
    elif .failure_notice==true and .stock_reply==null then "failure-notice:"+$m
    else empty end' "$ledger"
)

check_peer() {
  local mode=$1 evidence=$2 base=$3 result
  [[ "$base" =~ ^[0-9a-f]{40}$ ]] || refuse 'independent review base unreadable'
  [ -n "$TEAM" ] || refuse 'independent review requires --review-team AUTHOR,READER for fix evidence or proven delivery failure'
  [ -z "$PEER_DIGEST" ] || { [ "$PEER_MODE" = "$mode" ] && [ "$PEER_BASE" = "$base" ]; } || refuse 'independent review scope changed'
  SHADOW_DUE=1
  result=$(python3 -I "$HERE/lib/pr_review_peer.py" "$RUNTIME" "$REPO" "$PR" "$base" "$HEAD" "$TEAM" "$mode" "$evidence" "$PEER_DIGEST") \
    || refuse "${result:-independent review failed}; nothing merged"
  [[ "$result" =~ ^[0-9a-f]{64}$ ]] || refuse 'independent review missing evidence'
  PEER_DIGEST=$result PEER_MODE=$mode PEER_BASE=$base
  NOTE="independent review ($mode); not a Pro pass"
  say "$NOTE"
}

check_fix() {
  local facts="$S/original.json" base
  [ -n "$TEAM" ] || refuse 'fix evidence required: use --review-team AUTHOR,READER and record Review-test results'
  check_review_runtime
  "$RUNTIME/oracle-review.sh" --review-facts --json --repo "$(git rev-parse --show-toplevel)" \
    --pr "https://github.com/$REPO/pull/$PR" --candidate-head "$HEAD" >"$facts" || refuse 'original Pro fix evidence unavailable'
  jq -es --arg o "${REPO%/*}" --arg r "${REPO#*/}" --argjson p "$PR" --arg rv "$REVIEWED" --argjson p0 "$P0" --argjson p1 "$P1" '
    length==1 and (.[0] | .schema=="review-facts/v1" and .status=="accepted" and .pr==$p and
      .repository=={host:"github.com",owner:$o,repo:$r} and .review.reviewed_head==$rv and
      .review.verdict=="FIX-FIRST" and (.review.evidence_mode|IN("full-pr","scoped-delta")) and
      .review.open_p0==$p0 and .review.open_p1==$p1)' "$facts" >/dev/null || refuse 'original findings missing, changed or require a product decision'
  gh pr view "$PR" --repo "$REPO" --json headRefOid,baseRefOid >"$S/fix-target.json" || retry 'fix target unreadable'
  base=$(jq -er --arg h "$HEAD" 'select(.headRefOid==$h)|.baseRefOid' "$S/fix-target.json") || refuse 'fix target changed'
  check_peer fix "$facts" "$base"
}

check_review_runtime() {
  local runtime="$RUNTIME" plugin="$HERE/../plugins/pro-gate"
  local fields version cid cv cd xd
  local oracle="$runtime/oracle-review.sh" resolver="$plugin/skills/pro-gate/scripts/resolve-identity.sh"
  [ -x "$oracle" ] && [ -x "$resolver" ] && [ -f "$runtime/lib.sh" ] \
    || refuse "a Pro round is due ($WHY); no usable retained review runtime is available"
  fields=$(CLAUDE_PLUGIN_ROOT="$plugin" PRO_GATE_PLUGIN_MANIFEST="$plugin/.claude-plugin/plugin.json" "$resolver") \
    || refuse 'the promoted Pro review identity is unreadable'
  IFS=$'\t' read -r version cid cv cd xd <<<"$fields"
  [ -f "$runtime/VERSION" ] && [ "$(tr -d '[:space:]' <"$runtime/VERSION")" = "$version" ] \
    || refuse 'Pro runtime version differs from the promoted adapter; align them before landing'
  jq -e --arg id "$cid" --argjson v "$cv" --arg cd "$cd" --arg xd "$xd" \
    '. == {contract_id:$id,contract_version:$v,contract_digest:$cd,corpus_digest:$xd}' \
    "$runtime/review-decision-v1.json" >/dev/null \
    || refuse 'Pro runtime identity differs from the promoted adapter'
}

check_retained_review() {
  local runtime="$RUNTIME" oracle="$RUNTIME/oracle-review.sh" checkout proof decision
  check_review_runtime
  checkout=$(git rev-parse --show-toplevel) || refuse 'retained review validation needs a local PR worktree'
  # The proof binds the local tip, so a PR worktree left behind by a branch update (#1552) is
  # brought up to the head first; any other checkout is refused as before.
  if [ "$(git rev-parse HEAD)" != "$HEAD" ] && in_pr_worktree; then
    say "this worktree's tip is not PR #$PR's head ${HEAD:0:12}; fast-forwarding it"
    local ff=0
    ff_to_pr_head || ff=$?
    case "$ff" in
      2) retry "could not fetch PR #$PR's head ${HEAD:0:12} into this worktree (the fetch failed, or GitHub has not published it yet); nothing merged, re-run" ;;
      1) refuse "this worktree cannot fast-forward to PR #$PR's head ${HEAD:0:12} (local commits not on the PR, or local changes in the way); push or set them aside, then re-run" ;;
    esac
  fi
  [ "$(git rev-parse HEAD)" = "$HEAD" ] \
    || refuse "retained review validation must run from PR #$PR at ${HEAD:0:12}; no review was started"
  PROOF_SEQ=$((PROOF_SEQ + 1))
  proof="$S/review-proof-$PROOF_SEQ"
  decision="$S/review-decision.json"
  "$oracle" --prepare-review-evidence "$proof" --repo "$checkout" \
    --pr "https://github.com/$REPO/pull/$PR" --candidate-head "$HEAD" >"$S/review-paths.json" \
    || refuse 'fresh Pro review evidence could not be prepared; no review was started'
  PRO_GATE_REVIEW_ENDPOINT_PATCH="$proof/endpoint.patch" PRO_GATE_REVIEW_PR_EVIDENCE="$proof/pr-evidence.json" \
    "$oracle" --review-decision --json --repo "$checkout" --pr "https://github.com/$REPO/pull/$PR" \
    --diff "$proof/endpoint.patch" >"$decision" \
    || refuse 'retained Pro review decision could not be read; no review was started'
  # Use the shared validator, including its reducer replay, rather than trusting
  # a plausible outer action or a successful command exit. Keep sourcing scoped.
  if ! (
    # shellcheck source=/dev/null
    source "$runtime/lib.sh"
    [ "$(pg_review_decision_identity_json)" = "$(jq -cS . "$runtime/review-decision-v1.json")" ] &&
      jq -es 'length == 1' "$decision" >/dev/null &&
      pg_review_decision_envelope_valid "$decision"
  ); then refuse 'retained Pro review decision is invalid or incompatible'; fi
  jq -e --arg owner "${REPO%/*}" --arg repo "${REPO#*/}" --argjson pr "$PR" --arg head "$HEAD" '
    .facts.target == {host:"github.com",owner:$owner,repo:$repo,pr:$pr,head_oid:$head}
  ' "$decision" >/dev/null || refuse 'retained Pro review does not authorize this target'
  local loss mode=fallback
  if [ -n "$TEAM" ] && jq -e '.action=="run-granted-review" and .facts.prior_review.verdict=="NONE" and
      .facts.completed_results==[] and .facts.evidence.state=="matching" and .facts.governor.granted and
      (.facts.governor.continue_override or .facts.delivery.override | not) and
      .facts.active_index.state=="none" and .facts.reservation.state=="none" and
      (.facts.open_blocking==null or .facts.open_blocking==0)' "$decision" >/dev/null; then
    loss=$(delivery_source "$decision") || refuse 'no proven delivery failure for this revision; missing or partial review is not approval'
    if [[ "$loss" == failure-notice:* ]]; then
      refuse 'confirmed Gemini failure notice for this revision; no review delivered, no qualified fallback; nothing merged'
    fi
    [ "$PRO_FIXED" = 0 ] || mode=peer-fix
    check_peer "$mode" "$loss" "$(jq -r .metadata.target.base_oid "$proof/pr-evidence.json")"
  elif [ -n "$PEER_DIGEST" ] || ! jq -e '.action == "allow-existing-merge-workflow" and
      .effect_request.execution_class == "report-only" and .facts.open_blocking == 0' "$decision" >/dev/null; then
    refuse "retained Pro review does not authorize this merge ($(jq -r .reason "$decision")); no review was started$RETAINED_HINT"
  fi
  gh pr view "$PR" --repo "$REPO" --json headRefOid,baseRefOid >"$S/review-identity.json" \
    || retry 'retained review target could not be rechecked; nothing merged'
  jq -e --arg head "$HEAD" --slurpfile proof "$proof/pr-evidence.json" '
    .headRefOid == $head and .headRefOid == $proof[0].metadata.target.head_oid and
    .baseRefOid == $proof[0].metadata.target.base_oid
  ' "$S/review-identity.json" >/dev/null \
    || refuse 'retained review target changed after proof preparation; nothing merged'
  [ "$(git rev-parse HEAD)" = "$HEAD" ] || refuse 'local review head changed; nothing merged'
  if [ -z "$PEER_DIGEST" ]; then say "Pro round due ($WHY): retained review permits this merge ($(jq -r .reason "$decision"))"; fi
}

# A clean rounds record counts only for the head its round reviewed (#1531): line 2 of the
# record, "head<TAB><oid>", written from that run's own input binding. GitHub lists a PR's own
# commits (base commits left out, merges in) with their parents, at most 250 of them.
HEAD_BOUND=0 REVIEWED="" VOUCH_WHY="" FIXES=""
read_pr_commits() {
  gh api --paginate "repos/$REPO/pulls/$PR/commits?per_page=100" \
    --jq '.[] | {sha: .sha, parents: [.parents[].sha]}' >"$S/pr-commits.raw" \
    || retry "PR #$PR commit list unreadable"
  jq -s -c . "$S/pr-commits.raw" >"$S/pr-commits.json" || retry "PR #$PR commit list unparseable"
}
# The PR's change at one head as GitHub's compare shows it against a base commit: per file its
# status, old name and added and removed lines without positions or context (a patch-id), or
# its blob where GitHub shows no patch (binary). A merge from the base that only moves the
# PR's hunks keeps it; a merge that carries edits of its own, or resolves a conflict in the
# PR's lines, changes it. The compare lists at most 300 files; a Pro-due PR changes at least
# one, so an empty list reads as unknown.
CHANGE_SIG='if ((.files // []) | length) >= 300 then "too-many-files"
  elif ((.files // []) | length) == 0 then "no-files" else
  [(.files // [])[] | {f: .filename, o: .previous_filename, s: .status,
    c: (if .patch then [.patch | splits("\n") | select(test("^[-+]"))] else .sha end)}]
  | sort_by(.f) | tojson end'
pr_change() { gh api "repos/$REPO/compare/$1...$2?per_page=1" --jq "$CHANGE_SIG"; }
# 0 when HEAD is the reviewed head, or reaches it along first parents through merges whose
# second parent is not one of the PR's own commits (merges from the base branch, as `gh pr
# update-branch` makes) and the PR's change is still the one reviewed. Anything else sets
# VOUCH_WHY. A head the list does not show yet (it can trail a branch update) is re-read briefly.
reviewed_head_vouches() {
  local tries=0 tip was now
  [ "$HEAD" != "$REVIEWED" ] || return 0
  while :; do
    read_pr_commits
    VOUCH_WHY=$(jq -r --arg r "$REVIEWED" --arg h "$HEAD" '
      (map({key: .sha, value: .parents}) | from_entries) as $p
      | def walk($at; $n):
          if $at == $r then "ok"
          elif $n <= 0 then "unreachable"
          elif ($p | has($at)) | not then (if $at == $h then "head-missing" else "not-in-history" end)
          elif ($p[$at] | length) != 2 then "new-commit \($at)"
          elif ($p | has($p[$at][1])) then "merge-of-pr-commits \($at)"
          else walk($p[$at][0]; $n - 1) end;
        if length >= 250 then "too-many-commits"
        elif ($p | has($r)) | not then "not-in-history"
        else walk($h; length) end
    ' "$S/pr-commits.json") || retry "PR #$PR commit list unparseable"
    [ "$VOUCH_WHY" != ok ] || break
    [ "$VOUCH_WHY" = head-missing ] && [ "$tries" -lt 2 ] || return 1
    tries=$((tries + 1))
    sleep "$((POLL / 10 + 1))"
  done
  # Both compares run against HEAD's second parent, the newest base commit merged in: the PR's
  # change at HEAD, and the reviewed head's change against its own fork point (the base commit
  # only descends from it). The PR's own base oid can trail the base branch.
  tip=$(jq -r --arg h "$HEAD" 'first(.[] | select(.sha == $h) | .parents[1]) // empty' "$S/pr-commits.json")
  [[ "$tip" =~ ^[0-9a-f]{40}$ ]] || retry "PR #$PR's last merge from $BASE unreadable"
  was=$(pr_change "$tip" "$REVIEWED") || retry "the change PR #$PR's Pro round reviewed (${REVIEWED:0:12}) is unreadable"
  now=$(pr_change "$tip" "$HEAD") || retry "PR #$PR's change at ${HEAD:0:12} is unreadable"
  if [ "$was" = too-many-files ] || [ "$now" = too-many-files ]; then VOUCH_WHY=too-many-files; return 1; fi
  if [ "$was" = no-files ] || [ "$now" = no-files ]; then VOUCH_WHY=no-files; return 1; fi
  [ -n "$now" ] && [ "$was" = "$now" ] || { VOUCH_WHY=change-differs; return 1; }
}
vouch_text() {
  local sha=${VOUCH_WHY#* }
  case "$VOUCH_WHY" in
    new-commit\ *) printf 'commit %s is not a merge from %s' "${sha:0:12}" "$BASE" ;;
    merge-of-pr-commits\ *) printf 'merge %s brings in commits that are not from %s' "${sha:0:12}" "$BASE" ;;
    not-in-history|unreachable) printf 'that head is no longer in the PR'"'"'s history (rebased or force-pushed)' ;;
    head-missing) printf 'GitHub'"'"'s commit list for the PR does not show head %s yet' "${HEAD:0:12}" ;;
    too-many-commits) printf 'the PR has 250 or more commits, more than GitHub lists' ;;
    change-differs) printf 'the lines the PR adds and removes against %s differ from the ones reviewed (a merge carried edits of its own or resolved a conflict)' "$BASE" ;;
    too-many-files) printf 'the PR changes 300 or more files, more than GitHub'"'"'s compare lists' ;;
    no-files) printf 'GitHub'"'"'s compare shows the PR changing no files' ;;
    *) printf 'the commits since it could not be read (%s)' "$VOUCH_WHY" ;;
  esac
}
# --pro-fixed with a reviewed head: FIXES is the count of the PR's non-merge commits that are
# neither the reviewed head nor its ancestors, or a reason word when that cannot be told.
pro_fixed_after_reviewed() {
  read_pr_commits
  FIXES=$(jq -r --arg r "$REVIEWED" '
    . as $all | (map({key: .sha, value: .parents}) | from_entries) as $p
    | if length >= 250 then "too-many-commits"
      elif ($p | has($r)) | not then "not-in-history"
      else
        ({seen: {($r): true}, todo: [$r]}
         | until(.todo | length == 0;
             .todo[0] as $c | .todo = .todo[1:]
             | reduce ($p[$c][] | select(. as $q | $p | has($q))) as $q (.;
                 if .seen[$q] then . else .seen[$q] = true | .todo += [$q] end))
         | .seen) as $anc
        | [$all[] | .sha as $s | select((.parents | length) == 1 and (($anc | has($s)) | not))] | length | tostring
      end' "$S/pr-commits.json") || retry "PR #$PR commit list unparseable"
}
# Before each merge attempt: the head may have moved (pr-land's own branch update). A head the
# record can no longer vouch for drops to the retained-decision path.
recheck_reviewed_head() {
  [ "$HEAD_BOUND" = 1 ] || return 0
  reviewed_head_vouches && return 0
  say "PR #$PR's head ${HEAD:0:12} is past the clean round's reviewed head ${REVIEWED:0:12}: $(vouch_text); checking the retained review instead"
  HEAD_BOUND=0 DURABLE_REVIEW=1
}

# 2. A due Pro round must have finished, unless this exact identity has a
# separately reviewed operator-approved substitute. Neither path skips CI.
gh api --paginate "repos/$REPO/pulls/$PR/files?per_page=100" --jq '.[].filename' >"$S/files.txt" \
  || retry "PR #$PR file list unreadable"
WHY=""
if grep -q -E '^\.github/' "$S/files.txt"; then WHY=".github/"; fi
if grep -q -E '(^|/)migrations?/' "$S/files.txt"; then WHY="${WHY:+$WHY, }a migrations directory"; fi
if [ "$PRO" = 1 ]; then WHY="${WHY:+$WHY, }--pro"; fi
if [ -n "$WHY" ] && select_substitution; then
  SUBSTITUTION=1
  NOTE="operator-approved CE substitution; not a Pro pass"
  say "$NOTE for $REPO#$PR at $HEAD; evidence $(jq -r .evidence "$S/substitution.json")"
elif [ -n "$WHY" ]; then
  REC="${PRO_GATE_ROUNDS_DIR:-$RUNTIME/rounds}/$ROUND_KEY.last"
  if [ -n "$TEAM" ]; then
    if [ "${PR_LAND_REVIEW_SHADOW:-0}" = 1 ]; then
      SHADOW_DUE=1
    elif [ -d "$RUNTIME/fresh-reviews" ]; then
      if python3 -IB "$HERE/lib/pr_review_peer.py" --has-fresh "$RUNTIME" "$REPO" "$(jq -r .baseRefOid "$S/pr.json")" "$HEAD" "$HEAD_BRANCH" >&2; then
        SHADOW_DUE=1
      fi
    fi
  fi
  if [ ! -e "$REC" ] && [ ! -L "$REC" ]; then
    DURABLE_REVIEW=1
    # --pro-fixed tells fixes from reviewed work by the record; with none (never written, or
    # removed after pro-gate's retention window) it has nothing to apply to.
    if [ "$PRO_FIXED" = 1 ]; then
      RETAINED_HINT="; --pro-fixed was not applied: PR #$PR has no Pro rounds record to tell its fixes from reviewed work (pro-gate removes records after its retention window), so run /pro-gate for a new review of this head"
    fi
    check_retained_review
  else
  EPOCH="" P0="" P1=""
  IFS=$'\t' read -r EPOCH P0 P1 <"$REC" || true
  [[ "$EPOCH" =~ ^[0-9]+$ && "$P0" =~ ^[0-9]+$ && "$P1" =~ ^[0-9]+$ ]] || refuse "the Pro rounds record $REC is unreadable"
  # Line 2 names the head the round reviewed; anything else there counts as no head.
  REVIEWED=$(awk -F'\t' 'NR == 2 && NF == 2 && $1 == "head" {print $2}' "$REC") || REVIEWED=""
  [[ "$REVIEWED" =~ ^[0-9a-f]{40}$ ]] || REVIEWED=""
  # Legacy summaries can hide a product choice. A zero-count FIX-FIRST also
  # needs the reducer to distinguish deferred findings from no findings at all.
  if [ "$P0:$P1" = 0:0 ] && [ -n "$REVIEWED" ] && ! awk -F'\t' '
      NR==3 { ok=(NF==2 && $1=="verdict" && $2=="SHIP") }
      END { exit !(NR==3 && ok) }' "$REC"; then
    say 'round summary does not attest SHIP; checking the retained decision'
    REVIEWED=""
  fi
  if [ "$P0" = 0 ] && [ "$P1" = 0 ] && [ -z "$REVIEWED" ]; then
    say "Pro round due ($WHY): the last completed round left 0 open P0/P1 but recorded no reviewed head; checking the retained review instead"
    DURABLE_REVIEW=1
    check_retained_review
  elif [ "$P0" = 0 ] && [ "$P1" = 0 ]; then
    if reviewed_head_vouches; then
      HEAD_BOUND=1
      if [ "$HEAD" = "$REVIEWED" ]; then
        say "Pro round due ($WHY): the last completed round left 0 open P0/P1 at this head"
      else
        say "Pro round due ($WHY): the last completed round left 0 open P0/P1 at ${REVIEWED:0:12}; only merges from $BASE since"
      fi
    else
      say "Pro round due ($WHY): the clean round reviewed ${REVIEWED:0:12}, but $(vouch_text); checking the retained review instead"
      DURABLE_REVIEW=1
      check_retained_review
    fi
  elif [ "$PRO_FIXED" = 1 ] && [ -n "$REVIEWED" ]; then
    pro_fixed_after_reviewed
    case "$FIXES" in
      not-in-history) refuse "--pro-fixed, but the head PR #$PR's Pro round reviewed (${REVIEWED:0:12}) is no longer in its history (rebased or force-pushed), so fixes cannot be told from reviewed work" ;;
      too-many-commits) refuse "--pro-fixed, but PR #$PR has 250 or more commits, more than GitHub lists; fixes cannot be told from reviewed work" ;;
      ''|*[!0-9]*) retry "PR #$PR's commits since its Pro round could not be counted ($FIXES)" ;;
    esac
    [ "$FIXES" -gt 0 ] || refuse "--pro-fixed, but PR #$PR has no commit after the head its Pro round reviewed (${REVIEWED:0:12}); push the fixes first"
    check_fix
  elif [ "$PRO_FIXED" = 1 ]; then
    # Committer dates of the PR's own (non-merge) commits; a base update is a merge and
    # does not count as a fix.
    gh api --paginate "repos/$REPO/pulls/$PR/commits?per_page=100" \
      --jq '.[] | select((.parents | length) == 1) | .commit.committer.date' >"$S/dates.txt" \
      || retry "PR #$PR commit list unreadable"
    NEWER=0
    while IFS= read -r d; do
      t=$(date -d "$d" +%s 2>/dev/null) || continue
      [ "$t" -le "$EPOCH" ] || NEWER=$((NEWER + 1))
    done <"$S/dates.txt"
    [ "$NEWER" -gt 0 ] || refuse "--pro-fixed, but PR #$PR has no commit newer than its Pro round ($(date -u -d "@$EPOCH" +%FT%TZ)); push the fixes first"
    refuse 'no reviewed head for these findings; a newer commit date is not fix evidence'
  else
    refuse "the last Pro round on PR #$PR left $P0 open P0 and $P1 open P1; fix them, push, run the follow-up review (/pro-gate with --confirm <that review's file>), then re-run once it leaves none open"
  fi
  fi
fi

if [ "$SHADOW_DUE" = 1 ]; then
  if [ -n "$PEER_DIGEST" ]; then review_shadow blocked; else review_shadow current; fi
  SHADOW_DUE=0
fi

# 3. What the base branch requires: rulesets and classic protection, unioned (either alone
# undercounts). A 404 from classic protection means none; anything else is not a "none",
# with one exception. A private repo on a plan without branch protection (a free personal
# account) cannot carry rulesets or protection at all, and GitHub answers both reads with a
# 403 naming the plan. That exact message is a determinate "none". Any other 403 (rate
# limit, SSO, missing scope) stays unreadable.
plan_gated() { grep -q -F 'Upgrade to GitHub Pro or make this repository public' "$1" && grep -q -F 'HTTP 403' "$1"; }
GATED=0
if gh api "repos/$REPO/rules/branches/$BASE" >"$S/rules.json" 2>"$S/rules.err"; then :
elif plan_gated "$S/rules.err"; then echo '[]' >"$S/rules.json"; GATED=1
else retry "rules for $BASE unreadable: $(tr '\n' ' ' <"$S/rules.err" | cut -c1-200)"; fi
if gh api "repos/$REPO/branches/$BASE/protection/required_status_checks" >"$S/classic.json" 2>"$S/classic.err"; then :
elif grep -q -F 'HTTP 404' "$S/classic.err"; then echo '{}' >"$S/classic.json"
elif plan_gated "$S/classic.err"; then echo '{}' >"$S/classic.json"; GATED=1
else retry "classic protection for $BASE unreadable: $(tr '\n' ' ' <"$S/classic.err" | cut -c1-200)"; fi
[ "$GATED" = 0 ] || say "$BASE cannot carry rulesets or branch protection on this repo's plan (GitHub's plan-gated 403), so it requires no checks"
REQUIRED=$(jq -cn --slurpfile r "$S/rules.json" --slurpfile c "$S/classic.json" \
  '([$r[0][] | select(.type == "required_status_checks") | .parameters.required_status_checks[].context]
    + ($c[0].contexts // []) + [($c[0].checks // [])[].context]) | unique')
STRICT=$(jq -rn --slurpfile r "$S/rules.json" --slurpfile c "$S/classic.json" \
  '[$r[0][] | select(.type == "required_status_checks") | .parameters.strict_required_status_checks_policy] + [$c[0].strict // false] | any')
QUEUE=$(jq -r 'any(.[]; .type == "merge_queue")' "$S/rules.json")
# GitHub atomically pins only the head. A base read cannot bind a delayed queued merge.
if [ "$SUBSTITUTION" = 1 ] && [ "$QUEUE" = true ]; then
  refuse 'CE substitution cannot use a merge queue; the base identity is only a fresh pre-merge read'
fi

# Every reported check and every required one. A check passes on SUCCESS, SKIPPED or
# NEUTRAL, as GitHub's merge does. Within one workflow a not-yet-finished run (a queued
# re-run) is pending; otherwise the last to complete stands, so a re-run replaces the
# failure it re-ran. A required check that has not reported is pending.
VERDICT='
  def verdict: if .__typename == "StatusContext" then
      (if .state == "SUCCESS" then "pass" elif (.state == "PENDING" or .state == "EXPECTED") then "pending" else "fail" end)
    elif .status != "COMPLETED" then "pending"
    elif (.conclusion == "SUCCESS" or .conclusion == "SKIPPED" or .conclusion == "NEUTRAL") then "pass"
    else "fail" end;
  def checkname: (.name // .context);
  (.statusCheckRollup // []) as $all
  | [ (($req + [$all[] | checkname]) | unique)[] as $n
      | [ $all[] | select(checkname == $n) ] as $runs
      | if ($runs | length) == 0 then {name: $n, v: "pending", url: ""}
        else
          [ $runs | group_by(.workflowName // "")[]
            | if any(.[]; verdict == "pending") then {v: "pending", url: ""}
              else (sort_by(.completedAt // "") | last | {v: verdict, url: (.detailsUrl // .targetUrl // "")}) end ] as $g
          | if any($g[]; .v == "fail") then {name: $n, v: "fail", url: ([$g[] | select(.v == "fail") | .url] | first)}
            elif any($g[]; .v == "pending") then {name: $n, v: "pending", url: ""}
            else {name: $n, v: "pass", url: ""} end
        end ]'

wait_checks() {
  local deadline=$((SECONDS + WAIT)) grace=$((SECONDS + (WAIT < 180 ? WAIT : 180))) told=0 seen=0 n runs pend
  while :; do
    gh pr view "$PR" --repo "$REPO" --json headRefOid,mergeable,statusCheckRollup >"$S/checks.json" \
      || retry "checks on PR #$PR unreadable"
    [ "$(jq -r .headRefOid "$S/checks.json")" = "$HEAD" ] \
      || retry "PR #$PR's head moved from ${HEAD:0:12} while waiting; re-run to land the new head"
    [ "$(jq -r .mergeable "$S/checks.json")" != CONFLICTING ] \
      || refuse "PR #$PR conflicts with $BASE (a conflicting PR gets no CI); merge $BASE into it in its worktree, push, re-run"
    jq -c --argjson req "$REQUIRED" "$VERDICT" "$S/checks.json" >"$S/verdict.json" || retry 'checks unparseable'
    if jq -e 'any(.[]; .v == "fail")' "$S/verdict.json" >/dev/null; then
      finish 1 "red: $(jq -r 'map(select(.v == "fail") | "\(.name) \(.url)") | join("; ")' "$S/verdict.json")"
    fi
    # Workflow runs still going at this head: jobs behind `needs:` show up only when they start.
    runs=$(gh api "repos/$REPO/actions/runs?head_sha=$HEAD&per_page=100" \
      --jq '[.workflow_runs[] | select(.status != "completed") | .name] | unique | join(", ")') \
      || retry "workflow runs at ${HEAD:0:12} unreadable"
    n=$(jq 'length' "$S/verdict.json")
    pend=$(jq -r 'map(select(.v == "pending") | .name) | join(", ")' "$S/verdict.json")
    [ -z "$runs" ] || pend="${pend:+$pend, }workflow runs: $runs"
    if [ -z "$pend" ] && [ "$n" -gt 0 ]; then
      if [ "$seen" = 1 ]; then say "$n check(s) green at ${HEAD:0:12}"; return 0; fi
      seen=1   # one more read, for a workflow that registers late
    else
      seen=0
      if [ "$n" = 0 ] && [ -z "$runs" ] && [ "$SECONDS" -ge "$grace" ]; then
        [ "$ALLOW_NO_CHECKS" = 0 ] \
          || { say "no checks reported at ${HEAD:0:12}; merging (--allow-no-checks)"; return 0; }
        retry "no checks reported at ${HEAD:0:12} and $BASE requires none; pass --allow-no-checks to merge without any"
      fi
      [ "$SECONDS" -lt "$deadline" ] || retry "checks still pending after ${WAIT}s at ${HEAD:0:12}: ${pend:-none reported}"
      if [ "$told" = 0 ]; then say "waiting up to ${WAIT}s for checks at ${HEAD:0:12}: ${pend:-none reported yet}"; told=1; fi
    fi
    sleep "$POLL"
  done
}

update_branch() {
  [ -z "$PEER_DIGEST" ] || refuse 'independent review would change on branch update; update separately and review the new revision'
  [ "$SUBSTITUTION" = 0 ] || refuse 'review substitution identity would change on a branch update; obtain a new operator decision after updating separately'
  [ "$UPDATES" -lt "$MAX_UPDATES" ] || refuse "PR #$PR is still behind $BASE after $UPDATES update(s); $BASE keeps moving, re-run later"
  gh pr update-branch "$PR" --repo "$REPO" >&2 || retry "updating PR #$PR's branch from $BASE failed"
  UPDATES=$((UPDATES + 1))
  local new=""
  for _ in 1 2 3 4 5 6 7 8 9 10; do
    new=$(gh pr view "$PR" --repo "$REPO" --json headRefOid --jq .headRefOid) || new=""
    [ -z "$new" ] || [ "$new" = "$HEAD" ] || break
    sleep "$((POLL / 10 + 1))"
  done
  [ -n "$new" ] && [ "$new" != "$HEAD" ] || retry "PR #$PR's head did not move after the branch update"
  say "merged $BASE into PR #$PR's branch ($UPDATES of $MAX_UPDATES); new head ${new:0:12}"
  HEAD=$new
}

# The issues a merge will close, each as owner/name#N, and those no closing line (header
# comment) names. A closing line names an issue as #N (this repo), owner/name#N or an issues
# URL, matched without case.
CLOSES='
  ($self | ascii_downcase) as $me
  | ":?\\s*(?:#[0-9]|[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+#[0-9]|https?://github\\.com/)" as $ref
  | [ (.body // "") | split("\n")[] | rtrimstr("\r")
      | select(test("^\\s*(?:[-*+]\\s+|[0-9]+[.)]\\s+)?(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?)" + $ref; "i")
          or test("\\b(?:Close[sd]?|Fix(?:e[sd])?|Resolve[sd]?)" + $ref))
      | ( (scan("github\\.com/([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)/issues/([0-9]+)"; "i") | "\(.[0])#\(.[1])"),
          (scan("([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)#([0-9]+)") | "\(.[0])#\(.[1])"),
          (scan("(?<![A-Za-z0-9_./-])#([0-9]+)") | "\($me)#\(.[0])") )
      | ascii_downcase ] as $named
  | [ .closingIssuesReferences[] | "\(.repository.owner.login)/\(.repository.name)#\(.number)" ] as $all
  | {all: $all, prose: [ $all[] | select(ascii_downcase | IN($named[]) | not) ]}'

check_closes() {
  gh pr view "$PR" --repo "$REPO" --json body,closingIssuesReferences >"$S/closes.json" \
    || retry "PR #$PR's body and closing issues unreadable; nothing merged"
  jq -c --arg self "$REPO" "$CLOSES" "$S/closes.json" >"$S/closes.verdict.json" || retry 'closing issues unparseable'
  local all prose
  all=$(jq -r '.all | join(", ")' "$S/closes.verdict.json")
  prose=$(jq -r '.prose | join(", ")' "$S/closes.verdict.json")
  [ -z "$all" ] || say "PR #$PR will close: $all"
  [ -n "$prose" ] || return 0
  if [ "$ALLOW_PROSE" = 1 ]; then say "closing $prose though no closing-keyword line names it (--allow-prose-closes)"; return 0; fi
  refuse "PR #$PR would close $prose, which the body names only in prose (a lower-case close, fix or resolve mid-sentence) or not at all (a sidebar link); reword it (Refs #N) or write the close as its own Closes #N line and re-run, or re-run with --allow-prose-closes if the close is meant"
}

# A merge freeze another session holds (merge-freeze.sh). Returns 0 once a freeze that held the
# merge has ended, so the caller re-reads the checks (the head may have moved meanwhile), and 1
# when none held it. All the freezes one run meets share one --wait.
FREEZE_DEADLINE=""
wait_freeze() {
  local line rc held=0
  while :; do
    rc=0
    line=$(bash "$FREEZE" check --repo "$REPO" --pr "$PR") || rc=$?
    case "$rc" in
      0) [ "$held" = 0 ] || return 0; return 1 ;;
      1) ;;
      *) retry "${line:-the merge-freeze check failed (exit $rc)}; nothing merged" ;;
    esac
    [ -n "$FREEZE_DEADLINE" ] || FREEZE_DEADLINE=$((SECONDS + WAIT))
    [ "$SECONDS" -lt "$FREEZE_DEADLINE" ] || retry "$line; nothing merged, re-run once it ends"
    [ "$held" = 1 ] || say "waiting up to ${WAIT}s for a merge freeze to end: $line"
    held=1
    sleep "$POLL"
  done
}

# 4. Wait, merge the exact head; on a strict base with no queue, update a behind branch first.
if [ "$STRICT" = true ] && [ "$QUEUE" = false ] && [ "$(jq -r .mergeStateStatus "$S/pr.json")" = BEHIND ]; then
  update_branch
fi
while :; do
  wait_checks
  check_closes
  if wait_freeze; then continue; fi
  check_substitution_identity
  recheck_reviewed_head
  if [ "$DURABLE_REVIEW" = 1 ]; then check_retained_review; fi
  if [ "$PEER_MODE" = fix ]; then check_fix; fi
  # No independent route passed both historical controls (#1553). Keep the
  # full evidence and CI rechecks, but never let a peer receipt authorize landing.
  [ -z "$PEER_DIGEST" ] || refuse "$NOTE; advisory only, no qualified independent reviewer; nothing merged"
  if gh pr merge "$PR" --repo "$REPO" --squash --match-head-commit "$HEAD" >"$S/merge.out" 2>&1; then break; fi
  # The command can fail after GitHub merged (a client timeout): read the state before deciding.
  POST=$(gh pr view "$PR" --repo "$REPO" --json state,mergeStateStatus --jq '"\(.state) \(.mergeStateStatus)"') \
    || unconfirmed "the merge command failed and PR #$PR's state is unreadable"
  case "$POST" in
    MERGED\ *) say "the merge command failed, but PR #$PR is merged"; break ;;
    *\ BEHIND) update_branch ;;
    *\ DIRTY) refuse "PR #$PR conflicts with $BASE; merge $BASE into it in its worktree, push, re-run" ;;
    *) refuse "GitHub refused the merge of PR #$PR at ${HEAD:0:12} ($POST): $(tr '\n' ' ' <"$S/merge.out" | cut -c1-300)" ;;
  esac
done

# 5. Wait for the merge. A PR seen in a merge queue is waited on until --queue-wait runs out;
# out of the queue and still open twice in a row means the queue dropped it.
STATE_QUERY='query($owner:String!,$name:String!,$number:Int!){repository(owner:$owner,name:$name){pullRequest(number:$number){state isInMergeQueue mergeCommit{oid}}}}'
QUEUED=0 GONE=0 TRIES=0
QUEUE_DEADLINE=$((SECONDS + QUEUE_WAIT))
while :; do
  POST=$(gh api graphql -f owner="${REPO%/*}" -f name="${REPO#*/}" -F number="$PR" -f query="$STATE_QUERY" \
    --jq '.data.repository.pullRequest | "\(.state) \(.isInMergeQueue) \(.mergeCommit.oid // "")"') || POST=""
  case "$POST" in
    MERGED\ *) MERGED=${POST##* }; [ -z "$MERGED" ] || break ;;
    CLOSED\ *) refuse "PR #$PR was closed without merging after the merge was requested" ;;
    OPEN\ true\ *)
      [ "$QUEUED" = 1 ] || say "PR #$PR is in $BASE's merge queue; waiting up to ${QUEUE_WAIT}s for it to land"
      QUEUED=1 GONE=0 ;;
    OPEN\ false\ *)
      if [ "$QUEUED" = 1 ]; then
        GONE=$((GONE + 1))
        [ "$GONE" -lt 2 ] || refuse "PR #$PR left $BASE's merge queue without merging; read the merge group's checks"
      fi ;;
  esac
  TRIES=$((TRIES + 1))
  if [ "$QUEUED" = 1 ]; then
    [ "$SECONDS" -lt "$QUEUE_DEADLINE" ] \
      || unconfirmed "PR #$PR is still in $BASE's merge queue after ${QUEUE_WAIT}s; it lands by itself once its checks pass there"
    sleep "$POLL"
  else
    [ "$TRIES" -lt 6 ] || break
    sleep "$((POLL / 6 + 1))"
  fi
done
[ -n "$MERGED" ] || unconfirmed "PR #$PR is not shown as merged yet"
say "merged PR #$PR as ${MERGED:0:12}"
land_done
