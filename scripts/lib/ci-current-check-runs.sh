#!/usr/bin/env bash
# Sourced. The check runs that describe a head now, without the suites a
# newer run of the same workflow superseded (ci-current-check-runs.jq).
# Both responses reach jq on stdin: a ready PR's full check-run set exceeds
# the per-argument limit that --argjson hits (dotfiles#1584).

CI_CURRENT_LIB=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
# A ready flip or body edit waits this long, on the local clock, for the run
# it starts before trusting green.
CI_CURRENT_SETTLE_SECS=${CI_CURRENT_SETTLE_SECS:-90}
# A workflow-runs listing that leaves a GitHub Actions suite unclaimed is no
# verdict (ci-current-check-runs.jq, dotfiles#1636): both endpoints are read
# this many times in all, this many seconds apart, before the read fails. A
# count that is not a number fails the read after one, never reads forever.
CI_CURRENT_READ_TRIES=${CI_CURRENT_READ_TRIES:-3}
CI_CURRENT_RETRY_SECS=${CI_CURRENT_RETRY_SECS:-5}

# ci_current_check_runs <owner/repo> <sha> [<settle-epoch> <hold-until>]: one
# JSON array. <settle-epoch> is GitHub's time of the PR update that may start
# runs; <hold-until> is the local epoch after which it stops holding the head.
# Past that bound with no run created since the update, it says so on stderr.
# Fails, printing nothing, when either endpoint cannot be read, or when the
# workflow-runs listing still leaves an Actions suite unclaimed after
# CI_CURRENT_READ_TRIES reads; each such read says why on stderr.
ci_current_check_runs() {
  local checks workflows gap try=0 hold=false spent=false
  if [ "${3:-0}" -gt 0 ]; then
    if [ "$(date +%s)" -lt "${4:-0}" ]; then hold=true; else spent=true; fi
  fi
  while :; do
    try=$((try + 1))
    checks=$(gh api "repos/$1/commits/$2/check-runs" --paginate --slurp) || return 1
    workflows=$(gh api "repos/$1/actions/runs?head_sha=$2&per_page=100" --paginate --slurp) || return 1
    gap=$(printf '%s\n' "$checks" "$workflows" | jq -sr -L "$CI_CURRENT_LIB" \
      'include "ci-current-check-runs"; listing_gap_from_pages') || return 1
    [ -n "$gap" ] || break
    if ! [ "$try" -lt "$CI_CURRENT_READ_TRIES" ]; then
      printf 'ci-current: read %s of %s at %s: %s; failing the read\n' "$try" "$CI_CURRENT_READ_TRIES" "${2:0:7}" "$gap" >&2
      return 1
    fi
    printf 'ci-current: read %s of %s at %s: %s; reading again in %ss\n' \
      "$try" "$CI_CURRENT_READ_TRIES" "${2:0:7}" "$gap" "$CI_CURRENT_RETRY_SECS" >&2
    sleep "$CI_CURRENT_RETRY_SECS"
  done
  if [ "$spent" = true ] && [ "$(jq --argjson settle "$3" \
      'any(.[].workflow_runs[]?; (.created_at | fromdateiso8601) >= $settle)' <<<"$workflows" 2>/dev/null)" = false ]; then
    printf 'ci-current: no workflow run at %s was created after the update at %s within the settle bound; reading the runs listed\n' \
      "${2:0:7}" "$(date -u -d "@$3" +%FT%TZ)" >&2
  fi
  printf '%s\n' "$checks" "$workflows" | jq -sce -L "$CI_CURRENT_LIB" \
    --argjson settle "${3:-0}" --argjson hold "$hold" \
    'include "ci-current-check-runs"; current_check_runs_from_pages($settle; $hold)'
}
