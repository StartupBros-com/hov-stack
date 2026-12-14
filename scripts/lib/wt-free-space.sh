# shellcheck shell=bash
# wt-free-space.sh: refuse a new worktree when the disk that would hold it is nearly full.
# Sourced by wt-new.sh. It is a lib, not a block inside wt-new.sh, so that
# tests/wt-free-space.test.sh can drive it directly with a faked df.
#
# THE INCIDENT THIS GUARDS (2026-12-12): one campaign made 32 worktrees in two hours on a
# workstation, at 0.6 to 1 GiB each, and took its disk from 22 GB free to zero; every
# agent's writes then failed with "no space left on device". The sweeps cannot remove a
# worktree that is still in use, so refusing the next one is the only automatic stop.
#
# Scope: worktrees made by wt-new.sh only. Claude Code's own worktrees (EnterWorktree,
# and agents run with isolation: worktree) do not pass through this script.
#
# WT_NEW_MIN_FREE_GIB: the floor in GiB (default 20). 0 turns the check off for one run;
# anything that is not a whole number warns and falls back to 20.
# Returns 0 to proceed and 1 to refuse, with the reason on stderr. A df that fails or
# prints something unreadable warns and proceeds: a broken read must not stop every
# worktree on the machine.

WT_FREE_SPACE_DEFAULT_GIB=20

wt_free_space_check() { # <repo dir>
  local dir="$1" min="${WT_NEW_MIN_FREE_GIB:-$WT_FREE_SPACE_DEFAULT_GIB}" kib gib count
  case "$min" in
    '' | *[!0-9]*)
      echo "WARN: WT_NEW_MIN_FREE_GIB='$min' is not a whole number of GiB; using $WT_FREE_SPACE_DEFAULT_GIB" >&2
      min=$WT_FREE_SPACE_DEFAULT_GIB
      ;;
  esac
  [ "$min" -eq 0 ] && return 0
  # -P (POSIX format) and -k give the same columns on GNU and BSD/macOS df.
  kib=$(df -Pk "$dir" 2>/dev/null | awk 'NR == 2 { print $4 }')
  case "$kib" in
    '' | *[!0-9]*)
      echo "WARN: could not read free space for $dir; skipping the free-space check" >&2
      return 0
      ;;
  esac
  [ "$kib" -ge $((min * 1048576)) ] && return 0
  gib=$(awk -v k="$kib" 'BEGIN { printf "%.1f", k / 1048576 }')
  count=$(git -C "$dir" worktree list 2>/dev/null | wc -l | tr -d ' ')
  cat >&2 <<EOF
refusing a new worktree: the disk holding $dir has $gib GiB free, under the $min GiB floor.
This repo has ${count:-?} worktrees (the main checkout included). Free space first, then re-run:
  - merge or finish work in existing worktrees; see what can go: DRY_RUN=1 ~/.claude/scripts/wt-sweep.sh
  - plan other reclaimable space: python3 ~/.claude/scripts/reclaim-sweep.py
To create this one anyway: WT_NEW_MIN_FREE_GIB=0 ~/.claude/scripts/wt-new.sh ...
EOF
  return 1
}
