#!/usr/bin/env bash
# owner_repo_of() regression suite.
#
# Issue 391 (2026-08-17) found two bugs in the old one-line sed
# (`s#.*[:/]([^/]+/[^/.]+)(\.git)?$#\1#`):
#
#   1. `[^/.]+` forbade dots ANYWHERE in the repo name, so it silently failed
#      on this org's own `startupbros.com` and `willmitchell.com`.
#   2. `sed s###` passes a non-matching line through UNCHANGED, so a failure
#      returned the whole origin URL as if it were a slug — wt-new.sh then
#      handed `git@github.com:Owner/repo.git` straight to `gh --repo`.
#
# Both are planted negatives here: revert the helper and cases 1, 2 and the
# shapeless case all fail.
#
# Hermetic: throwaway repos under /tmp, no network, nothing in the fleet read.
set -uo pipefail

HERE=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
REPO_ROOT=$(CDPATH= cd -- "$HERE/../.." && pwd)
# shellcheck source=/dev/null
. "$REPO_ROOT/scripts/lib/gh-repo-helpers.sh"

TMP=$(mktemp -d /tmp/gh-repo-helpers-test.XXXXXX) || exit 1
trap 'rm -rf "$TMP"' EXIT

pass=0 fail=0
check() {
  local url="$1" want="$2" desc="$3" d got
  d=$TMP/r$((pass + fail))
  mkdir -p "$d"
  git -C "$d" init -q
  [ -n "$url" ] && git -C "$d" remote add origin "$url"
  got=$(owner_repo_of "$d")
  if [ "$got" = "$want" ]; then
    pass=$((pass + 1))
  else
    fail=$((fail + 1))
    printf 'FAIL: %s\n  origin: %s\n  got:    %s\n  want:   %s\n' \
      "$desc" "${url:-<none>}" "${got:-<empty>}" "${want:-<empty>}" >&2
  fi
}

# --- bug 1: dots are legal in a repo NAME -----------------------------------
check 'git@github.com:acme-org/website.git' \
  'acme-org/website' 'dotted repo name, scp-style'
check 'https://github.com/acme-org/personal-site' \
  'acme-org/personal-site' 'dotted repo name, https, no .git'

# --- bug 2: a non-match must be EMPTY, never the raw URL ---------------------
check 'justaname' '' 'shapeless origin yields empty, not the URL'
check '' '' 'no origin remote at all yields empty'

# --- shapes that must keep working exactly as before -------------------------
check 'https://github.com/StartupBros-com/hov-stack.git' \
  'StartupBros-com/hov-stack' 'https with .git'
check 'git@github.com:StartupBros-com/hov-stack' \
  'StartupBros-com/hov-stack' 'scp-style without .git'
check 'ssh://git@gitlab.com/group/sub/repo.git' \
  'sub/repo' 'nested groups take the last two segments'

# --- host-agnostic: the point of issue 391 -----------------------------------
check 'https://origin.cursor.com/acme/thing.git' \
  'acme/thing' 'non-github host still resolves'

# --- local paths resolve here ON PURPOSE ------------------------------------
# wt-new.test.sh's hermetic fixture points origin at a bare repo nested at
# .../fake/fake.git and expects "fake/fake". Do NOT add a "must be a remote
# URL" gate to this helper.
check "$TMP/somewhere/fake/fake.git" 'fake/fake' 'local bare-repo path (wt-new fixture shape)'

# --- gh_repo_slug: which repository a script acts on -------------------------
# A stub gh stands in for GitHub. Its bare `repo view` answers with gh's own
# guess among the remotes, which in a fork checkout was the upstream
# (2026-11-30: a hov-router worktree resolved to tombii/better-ccflare and
# pr-land.sh looked for its PR there).
mkdir -p "$TMP/bin"
cat >"$TMP/bin/gh" <<'STUB'
#!/usr/bin/env bash
printf '%s\n' "$*" >>"$GH_LOG"
case "$*" in
  "repo set-default --view") printf '%s' "${STUB_DEFAULT:-}"; exit "${STUB_DEFAULT_RC:-0}" ;;
  "repo view --json nameWithOwner --jq .nameWithOwner")
    [ -n "${STUB_GUESS:-}" ] || { echo 'none of the git remotes point to a known GitHub host' >&2; exit 1; }
    echo "$STUB_GUESS" ;;
  "repo view "*" --json nameWithOwner --jq .nameWithOwner")
    [ "${STUB_VIEW_RC:-0}" = 0 ] || { echo 'GraphQL: Could not resolve to a Repository' >&2; exit 1; }
    arg=${3%.git}; arg=${arg#*github.com}; arg=${arg#:}; arg=${arg#/}
    # The organisation was renamed; GitHub answers with the new name.
    [ "${arg%%/*}" = OldOrg ] && arg="NewOrg/${arg#*/}"
    echo "$arg" ;;
  *) echo "unexpected gh call: $*" >&2; exit 91 ;;
esac
STUB
chmod +x "$TMP/bin/gh"
export GH_LOG="$TMP/gh.log"

slug_case() {
  local desc=$1 want=$2 origin=${3:-} upstream=${4:-} d got rc
  d=$TMP/s$((pass + fail))
  mkdir -p "$d"
  git -C "$d" init -q
  [ -z "$origin" ] || git -C "$d" remote add origin "$origin"
  [ -z "$upstream" ] || git -C "$d" remote add upstream "$upstream"
  : >"$GH_LOG"
  got=$(PATH="$TMP/bin:$PATH" gh_repo_slug "$d"); rc=$?
  if [ "$got" = "$want" ] && { [ -n "$want" ] || [ "$rc" != 0 ]; }; then
    pass=$((pass + 1))
  else
    fail=$((fail + 1))
    printf 'FAIL: gh_repo_slug: %s\n  got: %s (rc %s)\n  want: %s\n  gh calls: %s\n' \
      "$desc" "${got:-<empty>}" "$rc" "${want:-<empty, nonzero>}" "$(tr '\n' ';' <"$GH_LOG")" >&2
  fi
}
no_bare_guess() {
  if grep -q -x -F 'repo view --json nameWithOwner --jq .nameWithOwner' "$GH_LOG"; then
    fail=$((fail + 1)); printf 'FAIL: gh_repo_slug: %s\n  gh calls: %s\n' "$1" "$(tr '\n' ';' <"$GH_LOG")" >&2
  else
    pass=$((pass + 1))
  fi
}

# The bug: origin is the fork, gh's guess is the upstream, no default is set.
STUB_GUESS=Upstream/project slug_case 'fork with an upstream remote: origin wins over gh'"'"'s guess' \
  Fork-Org/project git@github.com:Fork-Org/project.git https://github.com/Upstream/project.git
no_bare_guess 'fork with an upstream remote: gh is never asked to guess'
STUB_GUESS=Upstream/project slug_case 'https origin' Fork-Org/project \
  https://github.com/Fork-Org/project.git https://github.com/Upstream/project.git
STUB_GUESS=Upstream/project slug_case 'ssh:// origin' Fork-Org/project \
  ssh://git@github.com/Fork-Org/project.git https://github.com/Upstream/project.git
slug_case 'an origin under a renamed organisation answers with the new name' NewOrg/site.example \
  git@github.com:OldOrg/site.example.git
# A default someone recorded with `gh repo set-default` outranks origin.
STUB_DEFAULT=Chosen/repo STUB_GUESS=Upstream/project slug_case 'gh default set: it wins' Chosen/repo \
  git@github.com:Fork-Org/project.git https://github.com/Upstream/project.git
# Failures never fall through to another remote.
STUB_VIEW_RC=1 STUB_GUESS=Upstream/project slug_case 'origin GitHub cannot resolve: empty, nonzero' '' \
  git@github.com:Gone/project.git https://github.com/Upstream/project.git
no_bare_guess 'origin GitHub cannot resolve: never falls back to gh'"'"'s guess'
# No origin, or a local-path origin (the hermetic fixtures' shape): gh's guess, as before.
STUB_GUESS=Only/remote slug_case 'no origin: gh'"'"'s guess' Only/remote '' https://github.com/Only/remote.git
STUB_GUESS=Org/repo slug_case 'local-path origin: gh'"'"'s guess' Org/repo "$TMP/remote.git"
slug_case 'no origin and no GitHub remote: empty, nonzero' ''
STUB_GUESS='not a slug' slug_case 'a guess that is not owner/name: empty, nonzero' '' "$TMP/remote.git"
got=$(cd "$TMP" && PATH="$TMP/bin:$PATH" gh_repo_slug "$TMP/does-not-exist"); rc=$?
if [ -z "$got" ] && [ "$rc" != 0 ]; then pass=$((pass + 1)); else
  fail=$((fail + 1)); printf 'FAIL: gh_repo_slug: a missing directory: got %s rc %s\n' "$got" "$rc" >&2; fi
here=$PWD
PATH="$TMP/bin:$PATH" STUB_GUESS=Org/repo gh_repo_slug "$TMP/s0" >/dev/null
if [ "$PWD" = "$here" ]; then pass=$((pass + 1)); else
  fail=$((fail + 1)); printf 'FAIL: gh_repo_slug changed the caller'"'"'s directory to %s\n' "$PWD" >&2; fi

if [ "$fail" -eq 0 ]; then
  echo "ok — gh-repo-helpers: $pass/$pass assertions passed"
else
  echo "FAILED — gh-repo-helpers: $pass passed, $fail failed" >&2
  exit 1
fi
