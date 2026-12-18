#!/usr/bin/env bash
# Run only on the trusted main checkout. Never run a plugin or apply a PR artifact.
set -euo pipefail

if [ "${1:-}" = --list ]; then
  # Include withdrawn notes: the corresponding bot PR should be closed.
  {
    git ls-files -- 'plugins/*/docs/release-notes/pending/*' | cut -d/ -f2
    gh pr list --state open --limit 100 --json headRefName,isCrossRepository,author --jq \
      '.[] | select(.isCrossRepository == false and .author.is_bot) | .headRefName | select(test("^versions/[a-z0-9][a-z0-9-]*/auto-")) | split("/")[1]'
  } | LC_ALL=C sort -u
  exit
fi

if [ "$#" -eq 0 ]; then
  # Each plugin has its own budget. One slow remote must not prevent the
  # last name in the catalog from ever getting a turn.
  xargs -r -d '\n' -P 4 -n 1 timeout -k 5s 120s bash "$0" < "${RUNNER_TEMP:?}/release-plugins"
  exit
fi

name=$1
[[ "$name" =~ ^[a-z0-9][a-z0-9-]*$ ]] || exit 1
export BRANCH_PREFIX="versions/$name/auto-" DESIRED_BRANCH='' EXPECTED_DELTA=''
plan=$(python3 -IB tools/hov-guard/allocate_release.py plan "$name")
main=$(git rev-parse HEAD)
current=$(git ls-remote --exit-code origin refs/heads/main | cut -f1)
if [ "$main" != "$current" ]; then
  printf 'main moved; leave the next reconcile to pick up %s\n' "$name"
  exit 0
fi
if [ -n "$plan" ]; then
  read -r version tree <<<"$plan"
  # A pinned draft can still be waiting for assets. A newer card would strand
  # that draft: the publisher deliberately skips a version no longer pinned.
  prior=$(git show HEAD:.claude-plugin/marketplace.json | jq -ce --arg name "$name" '.plugins[] | select(.name == $name) | .metadata')
  id=$(jq -er '.releaseId | select(type == "number")' <<<"$prior")
  [[ "$id" =~ ^[0-9]+$ ]] || exit 1
  release=$(gh api "repos/${GITHUB_REPOSITORY:?}/releases/$id")
  if ! jq -e --arg tag "$name--v$(jq -er .version <<<"$prior")" \
    '.tag_name == $tag and .draft == false and .prerelease == false' <<<"$release" >/dev/null; then
    printf 'waiting for publication of %s release %s\n' "$name" "$id"
    exit 0
  fi
  EXPECTED_DELTA=$(git diff-tree --no-renames --raw --no-abbrev -r -z HEAD "$tree" | git hash-object --stdin)
  DESIRED_BRANCH="$BRANCH_PREFIX$EXPECTED_DELTA"
  open=$(gh pr list --state open --head "$DESIRED_BRANCH" --json number --jq '.[0].number // empty')
  if [ -z "$open" ]; then
    title="chore($name): release $version from queued notes"
    remote=$(git ls-remote --heads origin "refs/heads/$DESIRED_BRANCH")
    if [ -z "$remote" ]; then
      commit=$(git -c user.name='github-actions[bot]' -c user.email='41898282+github-actions[bot]@users.noreply.github.com' \
        commit-tree "$tree" -p "$main" -m "$title")
      git -c 'credential.helper=!gh auth git-credential' push origin "$commit:refs/heads/$DESIRED_BRANCH"
    fi
    gh pr create --base main --head "$DESIRED_BRANCH" --title "$title" \
      --body "Generated from reviewed $name notes at $main. Required CI regenerates the release from the merge base."
  fi
fi
bash release/scripts/repin-land.sh
