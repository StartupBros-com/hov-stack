#!/usr/bin/env bash
set -euo pipefail

# shellcheck source=/dev/null
source "$(dirname "${BASH_SOURCE[0]}")/prelude.sh"

commit() { git add -A; git -c user.name=t -c user.email=t@t commit -qm "${1:-fixture}"; }
plugin() {
  local name="$1" version="${2:-1.0.0}"
  mkdir -p "plugins/$name/.claude-plugin" "plugins/$name/skills/$name"
  printf '{"name":"%s","version":"%s"}\n' "$name" "$version" >"plugins/$name/.claude-plugin/plugin.json"
  printf '%s\n' "$version" >"plugins/$name/VERSION"
  printf 'fixture skill\n' >"plugins/$name/skills/$name/SKILL.md"
}
notes() {
  mkdir -p "plugins/$1/docs/release-notes"
  printf '## Highlights\n- Customers can install updates with a single command.\n' >"plugins/$1/docs/release-notes/v$2.md"
}

SCRIPT="$ROOT/release/scripts/plugin-ci.sh"
git init -q -b main "$TMP/repo"; cd "$TMP/repo"
printf 'seed\n' >seed; commit
export BASE_SHA
unset GITHUB_EVENT_PATH # CI's own PR title is not a fixture.
BASE_SHA="$(git rev-parse HEAD)"
plugin a
bash "$SCRIPT" plugins/a >"$TMP/out" || die 'added VERSION needs no notes'
pass 'an added VERSION needs no notes'
commit; BASE_SHA="$(git rev-parse HEAD)"
plugin a 2.0.0
reject 'VERSION bump requires release notes' bash "$SCRIPT" plugins/a
pass 'untagged bump requires notes'
git tag a--v2.0.0
bash "$SCRIPT" plugins/a >"$TMP/out" || die 'tagged version required notes'
pass 'existing tag exempts bump notes'
git tag -d a--v2.0.0 >/dev/null
notes a 2.0.0
bash "$SCRIPT" plugins/a >"$TMP/out" || die 'good bump notes'
pass 'customer-ready bump notes pass'
printf '## Highlights\n- feat: developer copy\n' >plugins/a/docs/release-notes/v2.0.0.md
reject 'raw commit subject' bash "$SCRIPT" plugins/a
pass 'bad release notes fail CI'
notes a 2.0.0
printf '3.0.0\n' >plugins/a/VERSION
reject 'VERSION 3.0.0 does not match manifest version 2.0.0' bash "$SCRIPT" plugins/a
pass 'lockstep mismatch names both versions'
plugin a 2.0.0
printf '{"name":"wrong","version":"2.0.0"}\n' >plugins/a/.claude-plugin/plugin.json
reject 'manifest name wrong does not match directory a' bash "$SCRIPT" plugins/a
pass 'manifest name must match directory'
plugin a 2.0.0; rm plugins/a/skills/a/SKILL.md
reject 'missing plugins/a/skills/a/SKILL.md' bash "$SCRIPT" plugins/a
pass 'missing skill is named'
plugin a 2.0.0; mkdir -p plugins/a/tests
cat >plugins/a/tests/ci.sh <<'CI'
#!/usr/bin/env bash
set -euo pipefail
test "$PWD" = "$EXPECTED_DIR" || exit 43
exit 42
CI
export EXPECTED_DIR="$PWD/plugins/a"
chmod +x plugins/a/tests/ci.sh
reject 'a tests/ci.sh failed' bash "$SCRIPT" plugins/a
pass 'failing plugin suite fails CI'
cat >plugins/a/tests/ci.sh <<'CI'
#!/usr/bin/env bash
set -euo pipefail
test "$PWD" = "$EXPECTED_DIR"
CI
bash "$SCRIPT" plugins/a >"$TMP/out" || die 'successful suite'
pass 'suite runs in the plugin directory'
chmod -x plugins/a/tests/ci.sh
reject 'plugins/a/tests/ci.sh exists but is not executable' bash "$SCRIPT" plugins/a
pass 'a non-executable suite is a failure, not a skip'
chmod +x plugins/a/tests/ci.sh
mkdir -p tests/plugins/a
printf '#!/usr/bin/env bash\nexit 42\n' >tests/plugins/a/ci.sh
chmod +x tests/plugins/a/ci.sh
reject 'tests/plugins/a/ci.sh failed' bash "$SCRIPT" plugins/a
pass 'a passing bundled suite cannot hide a failing external suite'
mv plugins/a/tests/ci.sh tests/plugins/a/ci.sh
bash "$SCRIPT" plugins/a >"$TMP/out" || die 'external suite in plugin directory'
chmod -x tests/plugins/a/ci.sh
reject 'tests/plugins/a/ci.sh exists but is not executable' bash "$SCRIPT" plugins/a
chmod +x tests/plugins/a/ci.sh
pass 'an external-only suite runs at the plugin root and must be executable'
for name in harness-optimizer papercut; do
  plugin "$name"
  reject "missing tests/plugins/$name/ci.sh" bash "$SCRIPT" "plugins/$name"
done
pass 'a missing external suite cannot silently disable plugin tests'
mkdir -p plugins/papercut/tests
printf '#!/bin/sh\nexit 0\n' >plugins/papercut/tests/ci.sh
chmod +x plugins/papercut/tests/ci.sh
bash "$SCRIPT" plugins/papercut >"$TMP/out" || die 'bundled-only Papercut suite'
mkdir -p tests/plugins/papercut
reject 'missing tests/plugins/papercut/ci.sh' bash "$SCRIPT" plugins/papercut
pass 'a bundled Papercut suite cannot hide an incomplete external suite'
plugin a 2.0.0-rc1
reject 'is not release semver' bash "$SCRIPT" plugins/a
pass 'prerelease VERSION is refused'
rm plugins/a/VERSION plugins/a/skills/a/SKILL.md
reject 'missing plugins/a/VERSION' bash "$SCRIPT" plugins/a
grep -Fq 'missing plugins/a/skills/a/SKILL.md' "$TMP/err" || die 'did not run all checks'
pass 'missing files do not stop other checks'

# The skill pack ships several skills and none named after itself; it still
# needs at least one skill directly under skills/.
plugin hov-stack 0.1.0; rm -r plugins/hov-stack/skills/hov-stack
mkdir -p plugins/hov-stack/skills/alpha; printf 'fixture skill\n' >plugins/hov-stack/skills/alpha/SKILL.md
bash "$SCRIPT" plugins/hov-stack >"$TMP/out" 2>"$TMP/err" || { cat "$TMP/err"; die 'skill pack without a self-named skill'; }
pass 'the skill pack needs no skill named after itself'
rm -r plugins/hov-stack/skills/alpha; mkdir -p plugins/hov-stack/skills/alpha/nested
printf 'fixture skill\n' >plugins/hov-stack/skills/alpha/nested/SKILL.md
reject 'missing plugins/hov-stack/skills/<skill>/SKILL.md' bash "$SCRIPT" plugins/hov-stack
pass 'a skill pack with no top-level skill is named'
plugin b; rm plugins/b/skills/b/SKILL.md
mkdir -p plugins/b/skills/other; printf 'fixture skill\n' >plugins/b/skills/other/SKILL.md
reject 'missing plugins/b/skills/b/SKILL.md' bash "$SCRIPT" plugins/b
pass 'only the skill pack is exempt from the self-named skill'
hook='{"hooks":{"PreToolUse":[{"matcher":"Bash","hooks":[{"type":"command","command":"true"}]}]}}'
rm -r plugins/b/skills; mkdir plugins/b/hooks; printf '%s\n' "$hook" >plugins/b/hooks/hooks.json
reject 'missing plugins/b/skills/b/SKILL.md' bash "$SCRIPT" plugins/b
pass 'a plugin that lost its skill is not let off for having hooks'
plugin git-guard 0.1.0; rm -r plugins/git-guard/skills; mkdir plugins/git-guard/hooks
for broken in '' 'not json' '{"hooks":{}}'; do
  printf '%s\n' "$broken" >plugins/git-guard/hooks/hooks.json
  reject 'plugins/git-guard/hooks/hooks.json registers no hook' bash "$SCRIPT" plugins/git-guard
done
printf '%s\n' "$hook" >plugins/git-guard/hooks/hooks.json
bash "$SCRIPT" plugins/git-guard >"$TMP/out" 2>"$TMP/err" || { cat "$TMP/err"; die 'hook plugin'; }
plugin hov-guard 0.1.0; rm -r plugins/hov-guard/skills; mkdir plugins/hov-guard/hooks
printf '%s\n' "$hook" >plugins/hov-guard/hooks/hooks.json
bash "$SCRIPT" plugins/hov-guard >"$TMP/out" 2>"$TMP/err" || { cat "$TMP/err"; die 'second hook plugin'; }
pass 'a hook plugin needs a registered hook in place of a skill'

# A bump while the previous version has not reached members (#702): the marketplace at
# the base still lists 1.0.0 while VERSION says 1.1.0, so the 1.2.0 notes must carry
# 1.1.0's Highlights. Notes older than the listed version (hov kept six drafts behind
# its published release) are never demanded.
git init -q -b main "$TMP/inflight"; cd "$TMP/inflight"
printf 'seed\n' >seed; commit
mkdir -p .claude-plugin plugins/c/docs/release-notes
printf '{"plugins":[{"name":"c","metadata":{"version":"1.0.0"}}]}\n' >.claude-plugin/marketplace.json
plugin c 1.1.0
printf '## Highlights\n- Customers can read the old changelog from the menu.\n' >plugins/c/docs/release-notes/v0.9.0.md
printf '## Highlights\n- Customers can roll back an update with one command.\n' >plugins/c/docs/release-notes/v1.1.0.md
commit; BASE_SHA="$(git rev-parse HEAD)"
plugin c 1.2.0
printf '## Highlights\n- Customers can pin an update to one version.\n\nChanges since v1.1.0:\n' >plugins/c/docs/release-notes/v1.2.0.md
reject 'v1.1.0 has not reached members' bash "$SCRIPT" plugins/c
grep -Fq "'Changes since v1.1.0' names a version members do not have" "$TMP/err" || { cat "$TMP/err"; die 'baseline line not checked through plugin-ci'; }
grep -Fq 'the marketplace at' "$TMP/err" || { cat "$TMP/err"; die 'the pin and base read are not named'; }
pass 'a bump over a version members do not have yet must carry its Highlights'
printf '## Highlights\n- Customers can pin an update to one version.\n- Customers can roll back an update with one command.\n\nChanges since v1.0.0:\n' >plugins/c/docs/release-notes/v1.2.0.md
bash "$SCRIPT" plugins/c >"$TMP/out" 2>"$TMP/err" || { cat "$TMP/err"; die 'carried notes rejected'; }
pass 'carried Highlights pass, and notes older than the listed version are not demanded'
plugin c 1.1.0
printf '{"plugins":[]}\n' >.claude-plugin/marketplace.json
commit; BASE_SHA="$(git rev-parse HEAD)"
plugin c 1.2.0
printf '## Highlights\n- Customers can pin an update to one version.\n' >plugins/c/docs/release-notes/v1.2.0.md
bash "$SCRIPT" plugins/c >"$TMP/out" 2>"$TMP/err" || { cat "$TMP/err"; die 'an unlisted plugin was asked to carry'; }
pass 'a plugin the marketplace does not list yet carries nothing'
plugin c 1.1.0
printf 'not json\n' >.claude-plugin/marketplace.json
commit; BASE_SHA="$(git rev-parse HEAD)"
plugin c 1.2.0
reject 'cannot read the version members have' bash "$SCRIPT" plugins/c
pass 'an unreadable marketplace fails the bump instead of skipping the check'

printf '%s plugin-ci checks passed\n' "$PASS"
