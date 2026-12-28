#!/usr/bin/env bash
# hosts.tsv + lib/profile.sh: the role model, and the two guards that depend on it.
#
# Roles answer "whose live state is canonical" by DECLARATION rather than by
# which machine someone happened to run `sync.sh push` on. Before this, workstation was
# canonical by accident.
#
# Planted negatives, each verified failing alone before this shipped:
#   declare a second workstation      -> case 4
#   let profile_role default a role   -> case 2
#   raise the shrink threshold        -> case 7
#   enable backup-harness in a role    -> case 6
#     set, or stop a satellite
#     disabling it
set -uo pipefail

REPO=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
pass=0 fail=0
ok()  { pass=$((pass + 1)); }
bad() { fail=$((fail + 1)); echo "FAIL: $*" >&2; }

ROLE_TMP=$(mktemp -d) || exit 1
trap 'rm -f -- "$ROLE_TMP/hosts.tsv"; rmdir "$ROLE_TMP"' EXIT
printf 'workstation-host\tworkstation\nsatellite-host\tsatellite\n' >"$ROLE_TMP/hosts.tsv"
DOTFILES_ROLE_FILE=$ROLE_TMP/hosts.tsv
export DOTFILES_ROLE_FILE
# shellcheck source=../lib/profile.sh
. "$REPO/lib/profile.sh"

# The role cases below resolve against the scratch roster above. Cases 1, 4 and 5
# check the host's real roster, which lives in the private overlay; a public
# checkout has none, and says so rather than checking the scratch copy it wrote.
REAL_ROSTER=""
if command -v overlay_dir >/dev/null 2>&1 && real_ov=$(overlay_dir 2>/dev/null) \
   && [ -r "$real_ov/hosts.tsv" ]; then
  REAL_ROSTER=$real_ov/hosts.tsv
fi
if [ -n "$REAL_ROSTER" ]; then
  # 1. Zero-run-green guard: the table must actually contain hosts.
  n=$(grep -cvE '^\s*(#|$)' "$REAL_ROSTER")
  [ "$n" -ge 1 ] && ok || bad "$REAL_ROSTER declares $n hosts, expected >=1"

  # 4. EXACTLY ONE workstation. Two would mean two machines pushing canonical
  #    state, which is the corruption the whole model exists to prevent.
  c=$(awk -F'\t' '!/^#/ && NF>=2 && $2=="workstation"' "$REAL_ROSTER" | wc -l)
  [ "$c" -eq 1 ] && ok || bad "$REAL_ROSTER declares $c workstations, must be exactly 1"

  # 5. Every declared role is one of the two known ones.
  u=$(awk -F'\t' '!/^#/ && NF>=2 && $2!="workstation" && $2!="satellite" {print $2}' "$REAL_ROSTER")
  [ -z "$u" ] && ok || bad "unknown role(s) in $REAL_ROSTER: $u"
else
  echo "host-roles: no overlay hosts.tsv here; roster cases 1, 4 and 5 not checked" >&2
fi

# 2. An UNMAPPED host resolves to nothing and returns non-zero. Defaulting would
#    be silent either way: "satellite" disables a workstation's timers,
#    "workstation" lets a second machine publish over the canonical one.
( unset DOTFILES_ROLE; profile_role no-such-host-xyz >/dev/null 2>&1 ) \
  && bad "unmapped host resolved to a role" || ok

# 3. Both real machines resolve, and to different roles.
w=$( unset DOTFILES_ROLE; profile_role workstation-host 2>&1 )
x=$( unset DOTFILES_ROLE; profile_role satellite-host 2>&1 )
[ "$w" = workstation ] && [ "$x" = satellite ] \
  && ok || bad "expected workstation-host=workstation satellite-host=satellite, got workstation-host=$w satellite-host=$x"

# 6. No role's timer set enables backup-harness.timer: it is opt-in, because
#    scripts/backup-harness.sh refuses a public origin. A satellite install still
#    disables it, since a second host writing the canonical backup duplicates or
#    clobbers the workstation's copy. Reads every line that puts a timer in the
#    set, which both roles share, the gates for dcg and the tools included.
sets=$(grep -o '\b_enable="[^"]*"' "$REPO/sync.sh")
leak=$(printf '%s\n' "$sets" | grep -F backup-harness || true)
if grep -Fq dcg-auto-update.timer <<<"$sets" && grep -Fq tools-auto-update.timer <<<"$sets" && [ -z "$leak" ]; then ok
else bad "expected the dcg and tools timers in the set, and no backup-harness, found: $sets"; fi
if grep -Fq "satellite) all_role_units=\"backup-harness.timer \$all_role_units\"" "$REPO/sync.sh"; then ok
else bad "a satellite install no longer disables backup-harness.timer"; fi

# 7. The shrink guard refuses the exact accident that motivated it (693 -> 46)
#    and permits an ordinary edit.
T=$(mktemp -d) || exit 1; trap 'rm -rf "$T"' EXIT
sed -n '/^push_shrink_guard() {/,/^}/p' "$REPO/sync.sh" > "$T/fn.sh"
[ -s "$T/fn.sh" ] || bad "push_shrink_guard not found in sync.sh"
# shellcheck source=/dev/null
. "$T/fn.sh"
seq 1 693 > "$T/canon"; seq 1 46 > "$T/small"; seq 1 650 > "$T/similar"
if push_shrink_guard "$T/small" "$T/canon" >/dev/null 2>&1; then
  bad "shrink guard accepted a 693->46 line loss"
elif push_shrink_guard "$T/similar" "$T/canon" >/dev/null 2>&1; then ok
else bad "shrink guard refused an ordinary 693->650 edit"; fi

# 8. push must consult the role. A grep, not a run: invoking push writes the repo.
grep -q 'profile_is workstation' "$REPO/sync.sh" \
  && ok || bad "sync.sh push does not gate on the workstation role"

# 8b. AND ITS REFUSAL MUST NOT ADVERTISE A HATCH THAT NO LONGER OPENS.
#
#     The message used to end "Deliberate exception: DOTFILES_ROLE=workstation
#     sync.sh push", which was true before the table existed. Both paths through
#     profile_role now close it -- a declared host has the table win over a
#     contradicting env var, and an undeclared host is refused the workstation
#     role outright -- and a declared satellite is the only thing that reaches
#     the refusal at all. So the message named a route to exactly the population
#     that cannot take it.
#
#     Pinned as a test rather than just fixed, because a stale error message is
#     invisible to every other check here: the gate was correct the whole time
#     and only its explanation had rotted. Cases 12 and 13 below prove the two
#     closures behaviourally; this one keeps the text honest about them.
#     Comment lines are stripped first. Without that this greps the comment
#     that EXPLAINS the removal and fails on a correct file -- the same
#     self-matching trap that made an earlier assertion in this harness vacuous
#     in the opposite direction.
_refusal=$(sed -n '/^push() {/,/^  fi$/p' "$REPO/sync.sh" | grep -v '^[[:space:]]*#' | grep -c 'DOTFILES_ROLE=workstation sync.sh push')
[ "${_refusal:-1}" -eq 0 ] \
  && ok || bad "push's refusal still advertises DOTFILES_ROLE=workstation, which no host can use"

# 9. The unmapped-host DRIFT must require a readable table. A tree with no
#    hosts.tsv is not an undeclared machine -- it is a partial checkout or a
#    hermetic fixture, and claiming "no role in hosts.tsv" where none exists
#    broke two suites for a condition neither was testing.
sync=$REPO/sync.sh
grep -q 'DOTFILES_ROLE_FILE:-.HERE/hosts.tsv' "$sync" \
  && ok || bad "unmapped-host drift is not gated on the table being readable"

# 10. But it must STILL fire when a table IS readable and this host is absent
#     from it -- otherwise case 9 is satisfied by deleting the check outright.
#     /dev/null is the minimal such table: readable, and containing no host.
#     Output is captured BEFORE matching: this suite runs `set -o pipefail`, and
#     `sync.sh check` exits 1 whenever it reports ANY drift, so piping it into
#     grep fails the pipeline even when the match succeeds. The first version of
#     this case failed for exactly that reason and not because the check was
#     broken -- a test asserting on the wrong thing looks identical to a bug.
_out=$(DOTFILES_ROLE_FILE=/dev/null bash "$sync" check 2>&1 || true)
case "$_out" in
  *"no role in hosts.tsv"*) ok ;;
  *) bad "unmapped host not reported even with a readable table" ;;
esac

# 11. THE TABLE BEATS THE ENVIRONMENT for a declared host. Previously
#     profile_role returned any nonempty DOTFILES_ROLE before consulting
#     hosts.tsv, so any process on any machine could claim `workstation` with one
#     env var and push canonical state -- defeating the feature this file exists
#     for. Verified against the real destructive case: DOTFILES_ROLE=workstation
#     sync.sh push from this satellite once replaced the workstation's 693-line
#     settings.json with the laptop's.
r=$( unset DOTFILES_ROLE; DOTFILES_ROLE=workstation profile_role satellite-host 2>&1 )
[ "$r" = satellite ] && ok || bad "DOTFILES_ROLE overrode a declared host (got '$r')"

# 12. An undeclared host cannot gain even satellite authority from the environment.
r=$( DOTFILES_ROLE=satellite profile_role no-such-host-xyz 2>&1 )
rc=$?
[ "$rc" -eq 1 ] && [ -z "$r" ] && ok || bad "undeclared host accepted satellite override (rc=$rc, output='$r')"

# 13. The enable phase must RECONCILE, not only enable. Without a disable path a
#     satellite keeps every singleton timer it already had, and the migration
#     this model exists for is a no-op against the real collision risk.
grep -q 'systemctl --user disable --now' "$REPO/sync.sh" \
  && ok || bad "no role-driven disable path in the enable phase"

# 14. An unrecognised role must be FATAL at setup and DRIFT at check. It used
#     to enable nothing while check() still called the host mapped, so a typo on
#     a rebuilt machine produced a green check and zero scheduled work.
grep -q 'unrecognised role' "$REPO/sync.sh" \
  && ok || bad "check() does not flag an unrecognised role"
grep -q 'profile_assert_known' "$REPO/sync.sh" \
  && ok || bad "profile_assert_known still has no consumer"

# 16. The WORKSTATION role requires a hosts.tsv row, unconditionally. An
#     unregistered host claiming it by environment variable is exactly the hole
#     the table exists to close -- push authority hangs off this role, and a
#     fresh machine, a CI runner or any third box could otherwise assert it.
r=$( DOTFILES_ROLE=workstation profile_role some-unregistered-box 2>&1 )
rc=$?
{ [ "$rc" -eq 1 ] && [ -z "$r" ]; } \
  && ok || bad "unregistered host was granted workstation by env var (rc=$rc, role='$r')"

# 17. Satellite also requires a roster row, with no override diagnostic.
r=$( DOTFILES_ROLE=satellite profile_role some-unregistered-box 2>&1 )
rc=$?
[ "$rc" -eq 1 ] && [ -z "$r" ] && ok || bad "unregistered host accepted satellite override (rc=$rc, output='$r')"

# 18. The cron-migrated role set is exactly two, and remains outside both
# base role sets (case 6's $sets). Workstation admission is dynamic per ownership scan, so
# hardcoding these into the workstation literal would bypass the safety gate.
critical=$(sed -n 's/^CRITICAL_SILENCE_TIMERS="\(.*\)"/\1/p' "$REPO/sync.sh")
[ "$(printf '%s\n' "$critical" | wc -w)" -eq 2 ] \
  && ok || bad "critical-silence role set does not contain exactly two timers"
for timer in \
  mcp-servers-update.timer \
  skills-update.timer; do
  case " $critical " in *" $timer "*) ok ;; *) bad "migrated role set omits $timer" ;; esac
  case "$sets" in *"$timer"*) bad "a base role set directly admits $timer" ;; *) ok ;; esac
done

# 19. Role reconciliation and U5's record CAS share the one named lock; a
# second lock would make each path individually serialized but jointly racy.
grep -q 'flock -n 8' "$REPO/sync.sh" \
  && grep -q 'CLAUDE_SYNC_CUTOVER_LOCK' "$REPO/sync.sh" \
  && ok || bad "role reconciliation does not acquire the shared cutover lock"

if [ "$fail" -eq 0 ]; then
  echo "ok — host roles: $pass/$((pass + fail)) assertions passed"
else
  echo "FAIL — host roles: $fail of $((pass + fail)) assertions failed" >&2
  exit 1
fi
