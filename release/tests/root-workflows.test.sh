#!/usr/bin/env bash
set -euo pipefail

# shellcheck source=/dev/null
source "$(dirname "${BASH_SOURCE[0]}")/prelude.sh"

cd "$ROOT"
files=(plugins-ci.yml auto-release.yml release.yml publish-staged-release.yml release-train.yml)
for file in "${files[@]}"; do yq -o=json '.' ".github/workflows/$file" >"$TMP/$file.json"; done
jq -e '.name == "ci" and (.on | keys == ["merge_group","pull_request","push"]) and .on.push.branches == ["main"]
  and (.on.push | has("paths") | not) and (.on.pull_request | . == null) and (.on.merge_group | . == null)
  and .jobs.changes.name == "changed plugins" and .jobs.ci.name == "ci"
  and .jobs.ci.needs == ["changes","plugin"] and .jobs.ci.if == "always()"
  and .jobs.plugin.strategy["fail-fast"] == false
  and (.jobs.plugin.if | contains("head.repo.fork == false"))' "$TMP/plugins-ci.yml.json" >/dev/null || die 'CI trigger/aggregate contract'
pass 'plugin CI always runs the aggregate with the trusted matrix guard'

# One base per run, from ci-base-sha.sh. The base a pull request event names goes stale as
# soon as main moves, and a run that reads it counts main's later commits as its own: every
# plugin they touched is then checked on a pull request that changed none.
base_contract() { # <plugins-ci json>
  jq -e '.jobs.changes.outputs.base == "${{ steps.base.outputs.base }}"
    and ([.jobs.changes.steps[] | select(.id == "base")]
      | (length == 1 and .[0].run == "release/scripts/ci-base-sha.sh >> \"$GITHUB_OUTPUT\""
        and .[0].env == {"EVENT_NAME":"${{ github.event_name }}","HEAD_SHA":"${{ github.sha }}",
          "PR_BASE_SHA":"${{ github.event.pull_request.base.sha }}",
          "MERGE_GROUP_BASE_SHA":"${{ github.event.merge_group.base_sha }}",
          "PUSH_BEFORE_SHA":"${{ github.event.before }}"}))
    and ([.jobs.changes.steps[] | select(.id == "changes")]
      | (length == 1 and .[0].env.BASE_SHA == "${{ steps.base.outputs.base }}"))
    and ([.jobs.plugin.steps[] | select(.env.BASE_SHA?)]
      | (length == 1 and .[0].env.BASE_SHA == "${{ needs.changes.outputs.base }}"))' "$1" >/dev/null
}
base_contract "$TMP/plugins-ci.yml.json" || die 'plugin CI base contract'
base_mutants=(
  "the selector reading the event base|(.jobs.changes.steps[] | select(.id == \"changes\") | .env.BASE_SHA) = \"\${{ github.event.pull_request.base.sha || github.event.before }}\""
  "the plugin job reading the event base|(.jobs.plugin.steps[] | select(.env.BASE_SHA?) | .env.BASE_SHA) = \"\${{ github.event.pull_request.base.sha || github.event.before }}\""
  'no merge group base|del(.jobs.changes.steps[] | select(.id == "base") | .env.MERGE_GROUP_BASE_SHA)'
  'the base step removed|del(.jobs.changes.steps[] | select(.id == "base"))'
)
for mutant in "${base_mutants[@]}"; do
  jq "${mutant#*|}" "$TMP/plugins-ci.yml.json" >"$TMP/base-mutant.json"
  if base_contract "$TMP/base-mutant.json"; then die "accepted plugin CI base mutant: ${mutant%%|*}"; fi
done
pass 'plugin CI takes one base per run from ci-base-sha.sh, never the base a pull request event names'
jq -e '.on | keys == ["push","workflow_dispatch"]' "$TMP/auto-release.yml.json" >/dev/null || die 'auto events'
jq -e --arg due "steps.decide.outputs.due == 'true'" \
  --arg tagif "steps.decide.outputs.due == 'true' && steps.identity.outputs.have_app == 'true'" \
  --arg failif "steps.decide.outcome == 'failure'" '
  .on.push == {"branches":["main"],"paths":["plugins/*/VERSION"]}
  and (.on.workflow_dispatch == null) and .concurrency == {"group":"auto-release-${{ github.sha }}","cancel-in-progress":false}
  and .jobs.release.permissions.contents == "read"
  and any(.jobs.release.steps[]; .id == "decide" and .["continue-on-error"] == true and .env.PARENT == "${{ github.event.before }}")
  and any(.jobs.release.steps[]; .id == "identity" and .if == $due)
  and any(.jobs.release.steps[]; .id == "mint" and .if == $tagif and .with.owner == "StartupBros-com" and .with["permission-contents"] == "write")
  and any(.jobs.release.steps[]; .id == "tag" and .if == $tagif and .env.RELEASE_TOKEN == "${{ steps.mint.outputs.token }}")
  and (.jobs.release.steps[-1] | .if == $failif and (.run | endswith("auto-release-decide.sh --fail-invalid")))' "$TMP/auto-release.yml.json" >/dev/null || die 'auto trigger/identity contract'
pass 'auto-release triggers only on VERSION paths or no-input dispatch, tags valid bumps before failing on an invalid one'
jq -e --arg ref "\${{ inputs.tag && format('refs/tags/{0}', inputs.tag) || github.ref }}" '
  .on.push.tags == ["*--v*"] and .on.workflow_dispatch.inputs.tag.required == true
  and .on.workflow_dispatch.inputs.tag.type == "string"
  and .jobs.stage.permissions == {"contents":"write","actions":"read"}
  and .jobs.stage.steps[0].with.ref == $ref
  and .jobs.stage.steps[-1].env.RELEASE_TAG == "${{ inputs.tag || github.ref_name }}"
  and .jobs.stage.steps[-1].env.GH_TOKEN == "${{ github.token }}"' "$TMP/release.yml.json" >/dev/null || die 'release tags and permissions'
pass 'staging checks out the tag and stages it with the job token under minimal permissions'
jq -e '.on | keys == ["workflow_dispatch"]' "$TMP/publish-staged-release.yml.json" >/dev/null || die 'publish trigger'
jq -e '.jobs.publish.steps[0].with.ref == "${{ github.event.repository.default_branch }}"
  and .jobs.publish.steps[-1].env.GH_TOKEN == "${{ steps.mint.outputs.token }}"
  and .jobs.publish.steps[-1].env.MARKETPLACE_TOKEN == "${{ github.token }}"' "$TMP/publish-staged-release.yml.json" >/dev/null || die 'publish checkout/token contract'
pass 'publish reads default branch and uses App token for publication'
for file in "${files[@]}" repin-reconcile.yml release-pins-refresh.yml plugin-previews.yml; do
  if grep -Eq -- 'RELEASE_PAT|--latest|--generate-notes|raw\.githubusercontent\.com' ".github/workflows/$file"; then die "forbidden workflow text: $file"; fi
  yq -o=json '.' ".github/workflows/$file" | jq -e '[.jobs[] | select(any(.steps[]?; (.uses // "") | startswith("actions/create-github-app-token")))
    | (.environment | if type == "object" then .name else . end)] | all(. == "release")' >/dev/null || die "mint environment $file"
done
pass 'release workflows have no forbidden shortcuts and mint only in release'
for file in auto-release.yml publish-staged-release.yml repin-reconcile.yml release-pins-refresh.yml; do
  yq -o=json '.' ".github/workflows/$file" | jq -e '[.jobs[] | select(any(.steps[]?; (.uses // "") | startswith("actions/create-github-app-token")))] | length >= 1' >/dev/null || die "no minting job: $file"
done
pass 'the four token-minting workflows each carry a minting job'
pins="$(grep -rhoE 'hov-tool-drop-announce\.yml@[0-9a-f]{40}' .github/workflows)"
[ "$pins" = hov-tool-drop-announce.yml@41bb6f811f1c1ad65f62c1ef32e696c60fb1d8c3 ] || die 'announce pin count/value'
jq -e --arg uses "StartupBros-com/hov-stack/.github/workflows/hov-tool-drop-announce.yml@41bb6f811f1c1ad65f62c1ef32e696c60fb1d8c3" \
  --arg announce "github.event.release.draft == false && github.event.release.prerelease == false && needs.verify.result == 'success'" '
  (.jobs.announce | has("with") | not)
  and .jobs.announce.permissions == {"contents":"read","id-token":"write"}
  and .jobs.announce.uses == $uses and .jobs.announce.needs == "verify" and .jobs.announce.if == $announce
  and .jobs.verify.if == "github.event.release.draft == false"
  and .on.release.types == ["published","edited"]' "$TMP/release-train.yml.json" >/dev/null || die 'announce caller contract'
grep -Fq '# U7-U9: prefix-aware announce guard, card-source helper, prefix-scoped releases' .github/workflows/release-train.yml || die 'announce pin comment'
pass 'exactly one canonical announce pin has the required comment and OIDC'
for file in "${files[@]}"; do
  jq -e '.permissions == {"contents":"read"} and all(.jobs[]; (has("uses") or .["runs-on"] == "ubuntu-24.04"))
    and all(.jobs[].steps[]? | select(.uses? | startswith("actions/checkout")?);
      .uses == "actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1" and .with["persist-credentials"] == false)
    and all(.jobs[].steps[]? | select(.uses? | startswith("actions/create-github-app-token")?);
      .uses == "actions/create-github-app-token@acaece7d8da19e4b5d04e168913c70a76932682e")
    and all(.jobs[].steps[]? | select(has("run")); (.run | rtrimstr("\n") | split("\n") | length) <= 2
      and (.run | test("^(bash )?(\\./)?release/scripts/")))' "$TMP/$file.json" >/dev/null || die "scripts/action pins/permissions: $file"
done
pass 'every run is a short script call; runners, pins and checkouts are hardened'

# General CI executes contributed code on hosted runners. Every pull request, a
# fork's included, gets its feedback through `pull_request`; a push runs it only on
# main, since a branch with a pull request got every run twice. No job leaves the
# checkout token in its git config.
# The tests run as parallel parts (#816). `test` keeps the required check's name and is
# the one job with an `if:`: always(), because a job whose `needs` failed is otherwise
# skipped, and a skipped required check counts as passed. It needs every part, and
# ci-aggregate.sh fails it unless each part succeeded. A part has no `if:` and no `needs`,
# so it can never be skipped and so pass the aggregate without running.
yq -o=json '.' .github/workflows/ci.yml >"$TMP/ci.yml.json"
cat >"$TMP/public-ci.jq" <<'PUBLICCI'
  (.on | keys == ["merge_group","pull_request","push"])
  and .on.pull_request == null and .on.merge_group == null and .on.push == {"branches":["main"]}
  and .permissions == {"contents":"read"}
  and (.jobs | keys == ["hooks","hov-guard-go","hov-guard-windows","hov-search","native-hooks","public-safety","setup","suites-1","suites-2","suites-3","test"])
  and .jobs.test.name == "setup, hooks, suites, secrets"
  and .jobs["public-safety"].name == "public-safety scan"
  and any(.jobs["suites-1"].steps[]; .run? == "bash tests/run-claude-tests.sh --shard 1/3")
  and any(.jobs["suites-2"].steps[]; .run? == "bash tests/run-claude-tests.sh --shard 2/3")
  and any(.jobs["suites-3"].steps[]; .run? == "bash tests/run-claude-tests.sh --shard 3/3")
  and .jobs["hov-guard-windows"]["runs-on"] == "windows-2025"
  and all(.jobs | del(.["hov-guard-windows"])[]; .["runs-on"] == "ubuntu-26.04")
  and all(.jobs[];
    (has("permissions") | not) and (has("environment") | not)
    and ([.steps[] | select((.uses // "") | startswith("actions/checkout@"))] | length == 1)
    and all(.steps[] | select((.uses // "") | startswith("actions/checkout@"));
      .with["persist-credentials"] == false))
  and all(.jobs | to_entries[] | select(.key != "test"); .value | (has("if") or has("needs")) | not)
  and .jobs.test.if == "always()"
  and (.jobs.test.needs | type == "array")
  and ((.jobs.test.needs | sort) == ([.jobs | keys[] | select(. != "test" and . != "public-safety")] | sort))
  and ([.jobs.test.steps[] | select(.run? == "release/scripts/ci-aggregate.sh")]
    | length == 1 and .[0].env == {"NEEDS_JSON": "${{ toJSON(needs) }}"} and (.[0] | has("if") | not))
PUBLICCI
jq -e -f "$TMP/public-ci.jq" "$TMP/ci.yml.json" >/dev/null || die 'public CI checkout/permission/participation contract'
pass 'general CI stays open on hosted read-only runners without persisted checkout credentials'
part_mutants=(
  'a part left out of needs|.jobs.test.needs -= ["hooks"]'
  'native-hooks left out of needs|.jobs.test.needs -= ["native-hooks"]'
  'hov-search left out of needs|.jobs.test.needs -= ["hov-search"]'
  'a suite shard left out of needs|.jobs.test.needs -= ["suites-3"]'
  'a part job outside needs|.jobs.lint = .jobs.hooks'
  'the summary job run only on success|.jobs.test.if = "success()"'
  'the summary job skipped on a cancel|.jobs.test.if = "!cancelled()"'
  'the summary job without an if|del(.jobs.test.if)'
  'no aggregate step|.jobs.test.steps |= map(select(.run? != "release/scripts/ci-aggregate.sh"))'
  'the aggregate step not fed needs|(.jobs.test.steps[] | select(.run? == "release/scripts/ci-aggregate.sh") | .env.NEEDS_JSON) = "{}"'
  'the aggregate step itself conditional|(.jobs.test.steps[] | select(.run? == "release/scripts/ci-aggregate.sh") | .if) = "success()"'
  "an if on a part|.jobs[\"suites-1\"].if = \"github.event_name != 'merge_group'\""
  'a part waiting on another|.jobs["suites-1"].needs = ["setup"]'
  'a missing shard|.jobs["suites-3"].steps |= map(if .run? == "bash tests/run-claude-tests.sh --shard 3/3" then .run = "bash tests/run-claude-tests.sh --shard 2/3" else . end)'
)
for mutant in "${part_mutants[@]}"; do
  jq "${mutant#*|}" "$TMP/ci.yml.json" >"$TMP/ci-mutant.json"
  if jq -e -f "$TMP/public-ci.jq" "$TMP/ci-mutant.json" >/dev/null; then die "accepted CI part mutant: ${mutant%%|*}"; fi
done
pass 'the required check needs every part on always() through the aggregate, and no part can be skipped'
for job in setup hooks native-hooks hov-search suites-1 suites-2 suites-3 test public-safety; do
  for mutation in 'del(.with["persist-credentials"])' '.with["persist-credentials"] = true'; do
    jq --arg job "$job" ".jobs[\$job].steps |= map(if ((.uses // \"\") | startswith(\"actions/checkout@\")) then $mutation else . end)" \
      "$TMP/ci.yml.json" >"$TMP/ci-mutant.json"
    if jq -e -f "$TMP/public-ci.jq" "$TMP/ci-mutant.json" >/dev/null; then
      die "accepted persisted checkout credentials in $job: $mutation"
    fi
  done
done
pass 'every general CI job rejects missing and enabled credential persistence'

# The three CI workflows. A pull request's runs share one group per pull request, so
# a newer push cancels the run it supersedes. A push runs them only on main, in a
# group of its own commit, so the run the release gate reads at a release commit is
# never queued behind or cancelled by the next merge (a pending run in a shared group
# is cancelled even without cancel-in-progress). GitHub compares group names
# case-insensitively across workflows, so each file keeps a literal prefix of its
# own: a `github.workflow` key would put ci.yml's `CI` and plugins-ci.yml's `ci` in
# one group, each cancelling the other on every push.
# All three also run on `merge_group`, unfiltered: each holds a check main requires, and a
# merge queue waits on every required check at the queue's own commit. A workflow without
# the trigger never reports there, and each queued pull request waits out the queue's
# timeout and is dropped.
yq -o=json '.' .github/workflows/validate.yml >"$TMP/validate.yml.json"
ci_trigger_contract() { # <workflow json> <group prefix>
  jq -e --arg group "$2-\${{ github.event.pull_request.number || github.sha }}" \
    --arg cancel "\${{ github.event_name == 'pull_request' }}" '
    (.on | keys == ["merge_group","pull_request","push"]) and .on.pull_request == null
    and .on.merge_group == null and .on.push == {"branches":["main"]}
    and .concurrency == {"group":$group,"cancel-in-progress":$cancel}' "$1" >/dev/null
}
for row in ci.yml:ci-yml plugins-ci.yml:plugins-ci-yml validate.yml:validate-yml; do
  ci_trigger_contract "$TMP/${row%%:*}.json" "${row#*:}" || die "CI trigger/concurrency contract: ${row%%:*}"
done
pass 'the three CI workflows run on a merge group, push only on main and cancel only a superseded pull request run, each in a group of its own'
ci_mutants=(
  'no merge group trigger|del(.on.merge_group)'
  'merge group limited to some branches|.on.merge_group = {"branches":["release"]}'
  'unfiltered push|.on.push = null'
  'push on every branch|.on.push = {"branches":["**"]}'
  'missing concurrency|del(.concurrency)'
  "group keyed on the ref|.concurrency.group = \"ci-yml-\${{ github.ref }}\""
  "main pushes sharing one group|.concurrency.group = \"ci-yml-\${{ github.event.pull_request.number || github.ref }}\""
  "group keyed on the workflow name|.concurrency.group = \"\${{ github.workflow }}-\${{ github.event.pull_request.number || github.sha }}\""
  "another workflow prefix|.concurrency.group = \"plugins-ci-yml-\${{ github.event.pull_request.number || github.sha }}\""
  'cancel-in-progress not limited to pull requests|.concurrency["cancel-in-progress"] = true'
)
for mutant in "${ci_mutants[@]}"; do
  jq "${mutant#*|}" "$TMP/ci.yml.json" >"$TMP/ci-trigger-mutant.json"
  if ci_trigger_contract "$TMP/ci-trigger-mutant.json" ci-yml; then die "accepted CI trigger mutant: ${mutant%%|*}"; fi
done
jq '.on.push = null' "$TMP/ci.yml.json" >"$TMP/ci-trigger-mutant.json"
if jq -e -f "$TMP/public-ci.jq" "$TMP/ci-trigger-mutant.json" >/dev/null; then die 'public CI contract accepted an unfiltered push'; fi
pass 'the CI trigger contract rejects a missing or filtered merge group, an unfiltered or every-branch push, a missing, shared or ref-keyed group, and cancelling outside pull requests'

# The trusted jobs run on a push to main, on a merge group and on a pull request from this
# repository; a pull request from a fork gets none of them. A job whose `if:` left the merge
# group out would be skipped there, and a skipped required check counts as passed: the queue
# would land the pull request with that check never run on the commit it tested.
TRUSTED="github.event_name == 'push' || github.event_name == 'merge_group' || (github.event.pull_request.head.repo.full_name == github.repository && github.event.pull_request.head.repo.fork == false)"
NO_MERGE_GROUP="github.event_name == 'push' || (github.event.pull_request.head.repo.full_name == github.repository && github.event.pull_request.head.repo.fork == false)"
trusted_jobs_contract() { # <plugins-ci json> <validate json>
  jq -e --arg t "$TRUSTED" '.jobs.plugin.if == "needs.changes.outputs.any == '\''true'\'' && (\($t))"' "$1" >/dev/null \
    && jq -e --arg t "$TRUSTED" '.jobs.syntax.if == $t
      and .jobs.full.if == "vars.HOV_SOURCES_PUBLIC == '\''true'\'' && (\($t))"
      and (.jobs["public-pr-syntax"].if | startswith("github.event_name == '\''pull_request'\'' && "))' "$2" >/dev/null
}
trusted_jobs_contract "$TMP/plugins-ci.yml.json" "$TMP/validate.yml.json" || die 'trusted job event contract'
jq --arg t "$NO_MERGE_GROUP" '.jobs.plugin.if = "needs.changes.outputs.any == '\''true'\'' && (\($t))"' "$TMP/plugins-ci.yml.json" >"$TMP/trusted-mutant.json"
if trusted_jobs_contract "$TMP/trusted-mutant.json" "$TMP/validate.yml.json"; then die 'accepted a plugin job that skips the merge group'; fi
jq --arg t "$NO_MERGE_GROUP" '.jobs.syntax.if = $t' "$TMP/validate.yml.json" >"$TMP/trusted-mutant.json"
if trusted_jobs_contract "$TMP/plugins-ci.yml.json" "$TMP/trusted-mutant.json"; then die 'accepted a syntax job that skips the merge group'; fi
jq --arg t "$NO_MERGE_GROUP" '.jobs.full.if = "vars.HOV_SOURCES_PUBLIC == '\''true'\'' && (\($t))"' "$TMP/validate.yml.json" >"$TMP/trusted-mutant.json"
if trusted_jobs_contract "$TMP/plugins-ci.yml.json" "$TMP/trusted-mutant.json"; then die 'accepted a pinned-sources job that skips the merge group'; fi
jq '.jobs["public-pr-syntax"].if = "github.event_name != '\''push'\''"' "$TMP/validate.yml.json" >"$TMP/trusted-mutant.json"
if trusted_jobs_contract "$TMP/plugins-ci.yml.json" "$TMP/trusted-mutant.json"; then die 'accepted the fork-only job running on a merge group'; fi
pass 'the plugin, syntax and pinned-sources jobs run on a merge group; the fork-only job stays on pull requests'

# The completed pins run is only a wake-up. Each preview uses the same trusted
# default-branch commit, never an upstream artifact or the pins lock.
yq -o=json '.' .github/workflows/plugin-previews.yml >"$TMP/previews.json"
jq -e --arg trigger "$(yq '.name' .github/workflows/release-pins-refresh.yml)" '
  .on == {"workflow_run":{"workflows":[$trigger],"types":["completed"]}}
  and .concurrency.group == "plugin-previews"
  and .permissions == {"contents":"read"} and (.jobs | keys == ["preview","select"])
  and (.jobs | tostring | contains("secrets.") | not)
  and all(.jobs[]; (has("permissions") or has("environment") | not)
    and .steps[0].uses == "actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1"
    and .steps[0].with == {"ref":"${{ github.sha }}","fetch-depth":0,"persist-credentials":false})
  and any(.jobs.select.steps[]; .id == "plan" and (.run | contains("prepare-overdue.py --matrix")))
  and .jobs.select.outputs.plugins == "${{ steps.plan.outputs.plugins }}"
  and .jobs.preview.needs == "select" and (.jobs.preview | has("outputs") | not)
  and .jobs.preview.strategy == {"fail-fast":false,"matrix":{"plugin":"${{ fromJSON(needs.select.outputs.plugins) }}"}}
  and any(.jobs.preview.steps[]; .env.PLUGIN == "${{ matrix.plugin }}" and .["timeout-minutes"] == 35
    and (.run | contains("prepare-overdue.py --plugin \"$PLUGIN\" --output-dir")))
  and any(.jobs.preview.steps[]; .uses == "actions/upload-artifact@cf430e030ddbb5b0abf93d22962f4752f3646cd9"
    and .with.name == "plugin-previews-${{ matrix.plugin }}-${{ github.run_attempt }}"
    and .with.path == "${{ runner.temp }}/previews/*.patch" and .with["retention-days"] == 7)' \
  "$TMP/previews.json" >/dev/null || die 'preview trigger, isolation or per-plugin budget'
pass 'review-only previews have their own lock, independent timeouts and distinct artifacts'

# The pins refresh runs downloaded programs, so only a read-only job with no secret may
# run them, and the job holding the bot's key takes nothing from it but rows that apply
# checks against the default branch it checked out itself.
yq -o=json '.' .github/workflows/release-pins-refresh.yml >"$TMP/release-pins-refresh.yml.json"
jq -e --arg main '${{ github.event.repository.default_branch }}' '
  .permissions == {"contents":"read"} and (.jobs | keys == ["land","refresh"])
  and .concurrency == {"group":"release-pins-refresh","cancel-in-progress":false}
  and (.jobs.refresh | has("needs") | not)
  and .jobs.refresh.permissions == {"contents":"read"} and (.jobs.refresh | has("environment") | not)
  and (.jobs.refresh | tostring | contains("secrets.") | not)
  and (.jobs.refresh.outputs | keys == ["rows"])
  and .jobs.land.needs == "refresh" and .jobs.land.environment == "release"
  and all(.jobs[].steps[] | select((.uses // "") | startswith("actions/checkout"));
    .uses == "actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1"
    and .with.ref == $main and .with["persist-credentials"] == false)
  and all(.jobs[]; [.steps[] | select((.uses // "") | startswith("actions/checkout"))] | length == 1)
  and all(.jobs.land.steps[] | select(has("uses"));
    .uses == "actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1"
    or .uses == "actions/create-github-app-token@acaece7d8da19e4b5d04e168913c70a76932682e")
  and all(.jobs.land.steps[]; (.run // "") | test("release-pins\\.sh +(verify|refresh)") | not)
  and any(.jobs.land.steps[]; (.run // "") | test("release-pins\\.sh apply "))
  and any(.jobs.refresh.steps[]; (.run // "") | test("release-pins\\.sh verify"))' \
  "$TMP/release-pins-refresh.yml.json" >/dev/null || die 'pins refresh job split'
pass 'pins refresh: downloaded programs run only in a read-only job with no secret; the land job applies rows to the default branch it checked out'

# repin-land.sh reads a card's check runs with the job's own token, since the bot App has
# no checks permission, and merges main into a failed card as the bot: a push made with
# the job's token starts no workflow, so the card's checks would never run again.
yq -o=json '.' .github/workflows/repin-reconcile.yml >"$TMP/repin-reconcile.yml.json"
land_tokens() { # workflow-json job
  jq -e --arg job "$2" --arg bot '${{ steps.bot.outputs.token }}' --arg own '${{ github.token }}' '
    .jobs[$job].permissions.checks == "read"
    and ([.jobs[$job].steps[] | select(.run == "./release/scripts/repin-land.sh")] | length == 1)
    and all(.jobs[$job].steps[] | select(.run == "./release/scripts/repin-land.sh");
      .env.GH_TOKEN == $bot and .env.CHECKS_TOKEN == $own)' "$1" >/dev/null
}
# A plugin's next version waits until its pinned release is public, so the version writer
# runs after the job that publishes it, and still runs when that job failed.
jq -e '
  .jobs.versions as $v | $v.environment == "release" and $v.permissions.contents == "read"
  and $v.permissions.checks == "read"
  and $v.needs == "reconcile" and ($v.if | startswith("${{ !cancelled() && ") and (contains("needs.") | not))
  and any(.jobs.reconcile.steps[]; (.run // "") | contains("release/scripts/repin-publish.sh"))
  and $v.steps[0].with.ref == "main" and $v.steps[0].with["fetch-depth"] == 0
  and $v.steps[0].with["persist-credentials"] == false
  and $v.steps[-1].env.GH_TOKEN == "${{ steps.bot.outputs.token }}"
  and $v.steps[-1].env.CHECKS_TOKEN == "${{ github.token }}"
  and $v.steps[-1].run == "bash release/scripts/allocate-versions.sh"
' "$TMP/repin-reconcile.yml.json" >/dev/null || die 'isolated release allocation from main'
pass 'the version writer reads main after repins publish, even when a repin fails, with no persisted checkout token'
land_tokens "$TMP/repin-reconcile.yml.json" reconcile || die 'repin land step tokens'
land_tokens "$TMP/release-pins-refresh.yml.json" land || die 'pins land step tokens'
jq 'del(.jobs.reconcile.permissions.checks)' "$TMP/repin-reconcile.yml.json" >"$TMP/tokens-mutant.json"
if land_tokens "$TMP/tokens-mutant.json" reconcile; then die 'accepted a repin land job without checks: read'; fi
jq '(.jobs.land.steps[] | select(.run == "./release/scripts/repin-land.sh") | .env.CHECKS_TOKEN) = "${{ steps.bot.outputs.token }}"' \
  "$TMP/release-pins-refresh.yml.json" >"$TMP/tokens-mutant.json"
if land_tokens "$TMP/tokens-mutant.json" land; then die 'accepted a pins land step that reads check runs with the bot token'; fi
jq '(.jobs.reconcile.steps[] | select(.run == "./release/scripts/repin-land.sh") | .env.GH_TOKEN) = "${{ github.token }}"' \
  "$TMP/repin-reconcile.yml.json" >"$TMP/tokens-mutant.json"
if land_tokens "$TMP/tokens-mutant.json" reconcile; then die 'accepted a repin land step that updates the card with the job token'; fi
pass 'both land steps read check runs with the job token under checks: read and update a card as the bot'

# The land job's branch key, run as the workflow writes it: the same rows on the same main
# repeat the key (a rerun opens nothing), and rows that differ only in their bytes (a
# publisher replaced a release's assets at the same version) change it, or the old branch
# would fail repin-land.sh's blob proof on every run. The blob output is the new table's.
jq -r '.jobs.land.steps[] | select(.id == "apply") | .run' "$TMP/release-pins-refresh.yml.json" >"$TMP/apply-step.sh"
[ -s "$TMP/apply-step.sh" ] || die 'no apply step in the land job'
SB="$TMP/apply-sandbox"
INSTALLER=plugins/hov-stack/skills/hov-setup/scripts/install-release.sh
mkdir -p "$SB/release/scripts" "$SB/${INSTALLER%/*}"
printf 'table v1\n' >"$SB/$INSTALLER"
# apply as the step uses it: the rows become the table, and PLAN_FILE gets the plan, which
# names versions only, so both row sets below produce the same plan.
cat >"$SB/release/scripts/release-pins.sh" <<'FAKEAPPLY'
#!/usr/bin/env bash
set -euo pipefail
[ "$1" = apply ] || exit 2
cp "$2" "$INSTALL_RELEASE"
printf 'gh\t2.1.0\t2.2.0\tlinux-x86_64\n' >"$PLAN_FILE"
FAKEAPPLY
chmod +x "$SB/release/scripts/release-pins.sh"
# The scratch repository must not inherit the caller's: a git hook exports GIT_INDEX_FILE
# (and the exec-bit mutant below sets it), and these commands would then write the scratch
# tree into that index.
GIT_REPO_VARS=(GIT_DIR GIT_WORK_TREE GIT_INDEX_FILE GIT_OBJECT_DIRECTORY GIT_COMMON_DIR)
sbgit() { env "${GIT_REPO_VARS[@]/#/-u}" git -C "$SB" "$@"; }
sbgit init -q
sbgit add -A
sbgit -c user.name=t -c user.email=t@example.invalid commit -qm base
apply_key() { # $1 = rows; prints "<key> <blob>"
  printf '%s\n' "$1" >"$TMP/rows"
  sbgit checkout -q -- "$INSTALLER"
  : >"$TMP/apply-out"
  ( unset "${GIT_REPO_VARS[@]}"
    cd "$SB" && ROWS_B64="$(base64 <"$TMP/rows" | tr -d '\n')" PLAN_FILE="$TMP/plan" \
      INSTALL_RELEASE="$INSTALLER" RUNNER_TEMP="$TMP" GITHUB_OUTPUT="$TMP/apply-out" \
      bash "$TMP/apply-step.sh" ) >/dev/null || die 'the apply step failed in the sandbox'
  grep -qx 'drift=true' "$TMP/apply-out" || die 'the apply step saw no drift'
  printf '%s %s\n' "$(sed -n 's/^key=//p' "$TMP/apply-out")" "$(sed -n 's/^blob=//p' "$TMP/apply-out")"
}
first="$(apply_key 'table v2 sha256 aaaa')"
again="$(apply_key 'table v2 sha256 aaaa')"
replaced="$(apply_key 'table v2 sha256 bbbb')"
[ -n "${first%% *}" ] && [ -n "${first#* }" ] || die "the apply step wrote no key or blob: $first"
[ "$first" = "$again" ] || die "the same rows on the same main gave two keys: $first / $again"
[ "${first%% *}" != "${replaced%% *}" ] || die "rows that differ only in bytes kept the key ${first%% *}"
[ "${replaced#* }" = "$(sbgit hash-object "$INSTALLER")" ] || die 'the blob output is not the new table'
pass 'pins branch key: the same rows on the same main repeat it; replaced bytes at the same version change it'

# Main moves without touching the table, as any other merge does: the key must hold, so
# the open PR the owner may be reviewing is kept. Keyed on main's sha, each day's run on
# a moved main replaced it. A push that edits the table changes the key, so a PR cut from
# the older table is superseded instead of conflicting.
printf 'unrelated\n' >"$SB/NOTES.txt"
sbgit add NOTES.txt
sbgit -c user.name=t -c user.email=t@example.invalid commit -qm 'unrelated merge'
moved="$(apply_key 'table v2 sha256 aaaa')"
[ "$moved" = "$first" ] || die "a main push that left the table alone changed the key: $first / $moved"
sbgit checkout -q -- "$INSTALLER"
printf 'table v1 edited\n' >"$SB/$INSTALLER"
sbgit add "$INSTALLER"
sbgit -c user.name=t -c user.email=t@example.invalid commit -qm 'table edit'
edited="$(apply_key 'table v2 sha256 aaaa')"
[ "${edited%% *}" != "${first%% *}" ] || die "a main push that edited the table kept the key ${first%% *}"
[ "${edited#* }" = "${first#* }" ] || die 'the same rows wrote a different table'
pass 'pins branch key: a main push that leaves the table alone keeps it; one that edits the table changes it'

# A script a workflow runs as ./release/scripts/X needs its exec bit in git, or the step
# fails with "Permission denied" on the first scheduled run.
grep -ohE '(run: |^[[:space:]]+)\./release/scripts/[A-Za-z0-9_.-]+' .github/workflows/*.yml | sed 's#.*\./##' | sort -u >"$TMP/run-scripts"
[ -s "$TMP/run-scripts" ] || die 'no ./release/scripts/ calls found in the workflows'
while IFS= read -r script; do
  [ "$(git ls-files -s -- "$script" | awk '{ print $1 }')" = 100755 ] || die "not executable in git: $script"
done <"$TMP/run-scripts"
pass "every ./release/scripts/ program a workflow runs is executable in git ($(wc -l <"$TMP/run-scripts" | tr -d ' ') scripts)"

# A floating tag or image moves under every open PR at once: on 2026-11-05 ubuntu-latest
# became ubuntu-26.04 and broke eight suites in ci.yml until #449 pinned it. Every workflow,
# not only the five above, names each action and reusable workflow by a full commit SHA
# and runs no job on a -latest image.
for wf in .github/workflows/*.yml; do
  yq -o=json '.' "$wf" | jq -e '
    ([.jobs[] | (.uses // empty), (.steps[]? | .uses // empty)]
      | all(startswith("./") or test("@[0-9a-f]{40}$")))
    and ([.jobs[] | .["runs-on"] // empty | if type == "array" then .[] else . end]
      | all(type != "string" or (test("-latest$") | not)))' >/dev/null ||
    die "floating action tag or -latest runner in $wf"
done
pass 'every workflow pins actions and reusable workflows to a commit SHA and no job runs on a -latest image'

if command -v actionlint >/dev/null; then
  workflows=()
  for file in "${files[@]}" release-pins-refresh.yml plugin-previews.yml; do workflows+=(".github/workflows/$file"); done
  actionlint -config-file .github/actionlint.yaml "${workflows[@]}" || die 'actionlint root workflows'
  pass 'actionlint accepts the root release workflows, pins refresh and previews'
fi

printf '%s root-workflows checks passed\n' "$PASS"
