#!/usr/bin/env bash
# py-env-upgrade.sh — the plan, apply, verify and roll-back steps that pipx-update.sh and
# uv-tool-update.sh share. Sourced, never run.
#
# Ceremony Test (HARNESS.md § Doctrine):
#   consumer    — pipx-update.sh and uv-tool-update.sh, hence tools-auto-update.timer.
#   gate        — the resolver's own plan under the release-age floor decides what moves
#                 (every package in the venv, not only the tool itself); a plan that
#                 changes a package's major version is re-planned under the longer major
#                 floor; a plan that would lower any package is never applied; after an
#                 apply the same plan must come back empty and `uv pip check` must pass,
#                 or the venv goes back to its pre-upgrade `uv pip freeze`; and a tool
#                 listed in the overlay file tool-smoke must also pass its smoke command
#                 after the upgrade if it passed before.
#   defect      — pipx-update.sh compared only the tool's own version, so a tool whose
#                 venv held stale dependencies printed "current" for ever (a filelock
#                 release with 30 OSV advisories, fixed two patches later). The two
#                 passes had also each grown their own plan and verify code. Metadata,
#                 console scripts and `uv pip check` all passed for a tool whose
#                 dependency upgrade (jinja2 3.0 -> 3.1, dropping `jinja2.Markup`) left it
#                 unable to start, and the run reported UPGRADED.
#   delete-when — pipx and uv gain a release-age floor and a dependency refresh of
#                 their own, or the two passes stop existing. The smoke check goes when
#                 pipx or uv verify that an upgraded tool still starts.
#
# A pass may define finish_env, run after a verified upgrade.
#
# The caller sets before sourcing or calling: UV (the uv binary), FLOOR, MAJOR_FLOOR,
# MAJOR_AGE_DAYS, DRY_RUN, HERE (the scripts directory) and want(array), and defines
# apply_env(). A pass sets per tool:
# name pkg cur reason py meta reqs(array) label promote, then calls process_tool.
# `meta` is the file holding the manager's record of the venv (pipx_metadata.json,
# uv-receipt.toml); it is snapshotted and restored with the venv.
#
# What the check is and is not: the tool's distribution metadata must read, every console
# script it declares must exist in the venv, and `uv pip check` must pass if it passed
# before. A console script is not run by default: an arbitrary tool's --version is not a
# safe thing to execute unattended, and importing its entry point can start a model load.
# That check cannot see a dependency upgrade that breaks the tool's imports, so a tool can
# opt in to being run. The overlay file tool-smoke ($TOOL_SMOKE_FILE, else tool-smoke in
# $HOV_STACK_OVERLAY or ~/.config/hov-stack) holds one tool per line, `<tool-name> <argv...>`
# (argv starts with the command, as in `scratch scratch --version`). A line whose first
# non-space character is `#` is a comment; a `#` anywhere else is part of a word. Names
# match like the skip files (case, - _ . alike) against the venv name or the package. The
# argv is split shell-word-wise (quotes, backslashes; empty words kept) and never evaluated or
# globbed. The operator picks an argv that only prints a version or help. For a listed tool
# the argv runs once before the upgrade and once more in verify_env, with stdin from
# /dev/null, the venv's bin directory first on PATH, a scratch working directory and
# `timeout` ($TOOL_SMOKE_TIMEOUT seconds, a positive integer, default 30; the command is
# killed 5 s after the TERM). The command's output goes to a file, so a child it leaves
# behind cannot hold the step past the timeout. Passed before and failing after is a verify
# failure, so the upgrade is rolled back; failing before is reported and never held against
# the upgrade, as with `uv pip check`. A line with a name and no argv, an argv with an
# unbalanced quote, an argv[0] that starts with `-`, or a bare argv[0] that is not an
# executable file in the venv's bin (so a renamed console script cannot pass by running some
# other program from the host's PATH) is reported as a WARN and the tool is treated as
# unlisted. An unlisted tool is checked as before. A `--version` or `--help` smoke may exit
# before importing every dependency: it catches a tool that no longer starts, not every
# broken import.
# Roll-back puts back the venv's packages and the manager's record file. It does not touch
# the manager's links in the tool bin directory, and it needs every pre-upgrade version to
# still be on the index (a yanked one fails the sync and is reported as ROLLBACK FAILED).

# The steps share the caller's per-tool variables (see above) by design.
# shellcheck disable=SC2154
say() { [ -x "$HERE/notify.sh" ] && "$HERE/notify.sh" "$1" "${2:-default}" >/dev/null 2>&1; return 0; }

# A systemd user service has no ~/.local/bin on PATH (see tool-update.sh).
find_cmd() {
  command -v "$1" 2>/dev/null && return 0
  [ -x "$HOME/.local/bin/$1" ] && printf '%s' "$HOME/.local/bin/$1"
}

selected() {
  [ ${#want[@]} -eq 0 ] && return 0
  local w; for w in "${want[@]}"; do [ "$w" = "$1" ] && return 0; done; return 1
}

norm() { printf '%s' "$1" | tr 'A-Z_.' 'a-z--' | sed 's/--*/-/g'; }

major() { printf '%s' "${1#*:}" | sed 's/^[vV]//; s/[^0-9].*//'; }

# skipped_in_file FILE NAME: 0 when NAME (any spelling) is listed in FILE.
skipped_in_file() {
  [ -f "$1" ] || return 1
  local line n; n=$(norm "$2")
  while IFS= read -r line; do
    line=${line%%#*}; line=$(printf '%s' "$line" | tr -d '[:space:]')
    [ -n "$line" ] && [ "$(norm "$line")" = "$n" ] && return 0
  done <"$1"
  return 1
}

# env_version PY PKG: the installed version on stdout. A warning python prints on stderr
# is dropped when the lookup works and is the message when it does not.
env_version() {
  local out
  out=$("$1" -W ignore -I -c 'import importlib.metadata as m, sys; print(m.version(sys.argv[1]))' "$2" 2>&1) || { printf '%s\n' "$out"; return 1; }
  printf '%s\n' "$out" | tail -1
}

# plan_env FLOOR REQ...: ask the resolver what `uv pip install --upgrade` would do in $py
# under FLOOR. Sets PLAN_CHANGES to "package<TAB>old<TAB>new" lines (old is empty for a
# new package, new for a removed one). Returns 1, with PLAN_ERR set, when the resolver fails.
plan_env() {
  local floor=$1 out rc; shift
  PLAN_ERR=""; PLAN_CHANGES=""
  out=$(UV_EXCLUDE_NEWER=$floor timeout 120 "$UV" pip install --dry-run --upgrade \
          --python "$py" "$@" 2>&1)
  rc=$?
  if [ $rc -ne 0 ]; then PLAN_ERR=$(printf '%s' "$out" | tail -1); return 1; fi
  PLAN_CHANGES=$(printf '%s\n' "$out" | awk '
    function n(s) { s = tolower(s); gsub(/[-_.]+/, "-", s); return s }
    /^ - [^ =]+==/ { split(substr($0, 4), a, "=="); old[n(a[1])] = a[2]; ord[++k] = n(a[1]); next }
    /^ \+ [^ =]+==/ { split(substr($0, 4), a, "=="); nw[n(a[1])] = a[2]; ord[++k] = n(a[1]); next }
    END { for (i = 1; i <= k; i++) { p = ord[i]; if (seen[p]++) continue
          if (old[p] != "" && old[p] == nw[p]) continue   # a reinstall, not a change
          print p "\t" old[p] "\t" nw[p] } }')
  return 0
}

# classify_plan: PLAN_MAJOR and PLAN_DOWN hold the changed lines of PLAN_CHANGES that cross
# a new major version (a lowering is never one) or lower a package. "Lower" is PEP 440 order (1.0.0rc1 is below 1.0.0;
# `sort -V` ranks it above), judged by the host's python3; a version it cannot parse counts
# as lowered, so the tool is left alone rather than applied blind.
classify_plan() {
  local p o n down
  PLAN_MAJOR=""; PLAN_DOWN=""
  while IFS=$'\t' read -r p o n down; do
    [ -n "$p" ] || continue
    [ "$down" != 1 ] && [ "$(major "$o")" != "$(major "$n")" ] && PLAN_MAJOR+="$p"$'\t'"$o"$'\t'"$n"$'\n'
    [ "$down" = 1 ] && PLAN_DOWN+="$p"$'\t'"$o"$'\t'"$n"$'\n'
  done < <(printf '%s\n' "$PLAN_CHANGES" | python3 -I -c '
import re, sys
PRE = {"a": 0, "alpha": 0, "b": 1, "beta": 1, "c": 2, "rc": 2, "pre": 2, "preview": 2}
RX = re.compile(r"^(?:(\d+)!)?v?(\d+(?:\.\d+)*)(?:[-_.]?(alpha|beta|preview|pre|rc|a|b|c)[-_.]?(\d*))?"
                r"(?:(?:-(\d+))|(?:[-_.]?(?:post|rev|r)[-_.]?(\d*)))?(?:[-_.]?dev[-_.]?(\d*))?(?:\+.*)?$")
def key(v):
    m = RX.match(v.strip().lower())
    if not m:
        return None
    epoch, rel, pre, pren, post_n, post_w, dev = m.groups()
    nums = [int(x) for x in rel.split(".")]
    while len(nums) > 1 and nums[-1] == 0:
        nums.pop()
    is_post = post_n is not None or post_w is not None
    post = int(post_n or post_w or 0) if is_post else -1
    is_dev = dev is not None
    if pre:
        pk = (0, PRE[pre], int(pren or 0))
    elif is_dev and not is_post:
        pk = (-1, 0, 0)
    else:
        pk = (1, 0, 0)
    return (int(epoch or 0), nums, pk, post, int(dev or 0) if is_dev else float("inf"))
for line in sys.stdin:
    f = line.rstrip("\n").split("\t")
    if len(f) < 3 or not f[0] or not f[1] or not f[2] or f[1] == f[2]:
        continue
    a, b = key(f[1]), key(f[2])
    print(f[0], f[1], f[2], 1 if a is None or b is None or a > b else 0, sep="\t")
')
  return 0
}

# plan_field LINES PACKAGE FIELD(2=old, 3=new): one field of PACKAGE's line, empty if none.
plan_field() { printf '%s\n' "$1" | awk -F'\t' -v p="$(norm "$2")" -v f="$3" '$1 == p { print $f; exit }'; }

# deps_text: the plan lines other than the tool itself, "pkg old->new, ...", first six.
deps_text() {
  printf '%s\n' "$PLAN_CHANGES" | awk -F'\t' -v main="$(norm "$pkg")" '
    $1 != "" && $1 != main { c++; if (c <= 6) s = s (s == "" ? "" : ", ") $1 " " ($2 == "" ? "new" : $2) "->" ($3 == "" ? "removed" : $3) }
    END { if (c > 6) s = s ", and " (c - 6) " more"; print s }'
}

# smoke_lookup NAME PKG: set SMOKE_ARGV (empty when the tool is not listed in $TOOL_SMOKE_FILE
# or its line is unusable) and SMOKE_ERR (set when the line is unusable). The first line
# naming NAME or PKG wins. python3 does the shell-word split, so nothing is evaluated or
# globbed; it writes NUL-delimited words, which keeps empty words.
TOOL_SMOKE_FILE=${TOOL_SMOKE_FILE:-${HOV_STACK_OVERLAY:-$HOME/.config/hov-stack}/tool-smoke}
smoke_lookup() {
  local words=()
  SMOKE_ARGV=(); SMOKE_ERR=""
  [ -f "$TOOL_SMOKE_FILE" ] || return 0
  mapfile -d '' -t words < <(python3 -I -c '
import re, shlex, sys
def n(s): return re.sub(r"[-_.]+", "-", s.lower())
want = {n(a) for a in sys.argv[2:]}
def out(*w): sys.stdout.write("".join(x + "\0" for x in w)); sys.exit(0)
for raw in open(sys.argv[1], encoding="utf-8-sig", errors="replace"):
    if not raw.strip() or raw.lstrip().startswith("#"):
        continue
    try:
        lex = shlex.shlex(raw, posix=True); lex.whitespace_split = True; lex.commenters = ""
        words = list(lex)
        err = ""
    except ValueError as e:
        words = raw.split()[:1]
        err = str(e)
    if not words or n(words[0]) not in want:
        continue
    if err:
        out("ERR", "unparsable argv (" + err + ")")
    elif len(words) < 2:
        out("ERR", "no argv after the tool name")
    elif words[1].startswith("-"):
        out("ERR", "argv starts with an option, not a command")
    else:
        out("OK", *words[1:])
out("NONE")
' "$TOOL_SMOKE_FILE" "$@" 2>/dev/null)
  case ${words[0]:-} in
    NONE) return 0 ;;
    ERR) SMOKE_ERR=${words[1]}; return 0 ;;
    OK) SMOKE_ARGV=("${words[@]:1}") ;;
    *) SMOKE_ERR="could not read $TOOL_SMOKE_FILE"; return 0 ;;
  esac
  case ${SMOKE_ARGV[0]} in
    */*) ;;
    *) if [ ! -f "$(dirname "$py")/${SMOKE_ARGV[0]}" ] || [ ! -x "$(dirname "$py")/${SMOKE_ARGV[0]}" ]; then
         SMOKE_ERR="${SMOKE_ARGV[0]} is not an executable in the venv's bin"; SMOKE_ARGV=()
       fi ;;
  esac
  return 0
}

# smoke_secs: SMOKE_SECS is $TOOL_SMOKE_TIMEOUT when it is a positive integer (`timeout 0`
# would switch the limit off), else 30 with a WARN when it was set to something else.
smoke_secs() {
  SMOKE_SECS=30
  case ${TOOL_SMOKE_TIMEOUT:-} in
    "") ;;
    0*|*[!0-9]*) echo "  WARN TOOL_SMOKE_TIMEOUT '$TOOL_SMOKE_TIMEOUT' is not a positive integer; using 30" ;;
    *) SMOKE_SECS=$TOOL_SMOKE_TIMEOUT ;;
  esac
}

# smoke_run: run SMOKE_ARGV as the header describes. Prints the last line of its output, or
# "timed out after Ns" when `timeout` itself sent a signal (its --verbose line, kept apart from
# the command's output, says so; an exit status of 124 or 137 does not, a tool can exit with
# either), else "exit N" for an empty output. Returns the command's status.
smoke_run() {
  local scratch out rc secs=${SMOKE_SECS:-30}
  scratch=$(mktemp -d) || { echo "no scratch directory"; return 1; }
  (cd "$scratch" && PATH="$(dirname "$py"):$PATH" timeout --verbose -k 5 "$secs" \
     bash -c 'exec >"$0" 2>&1; exec "$@"' "$scratch/out" "${SMOKE_ARGV[@]}" </dev/null 2>"$scratch/timeout")
  rc=$?
  if grep -q '^timeout: sending signal' "$scratch/timeout" 2>/dev/null; then out="timed out after ${secs}s"
  else
    out=$(tr -d '\r' <"$scratch/out" | awk 'NF { l = $0 } END { print substr(l, 1, 300) }')
    out=${out:-exit $rc}
  fi
  rm -rf "${scratch:?}"
  echo "$out"
  [ $rc -ne 0 ] && return $rc
  return 0
}

# verify_env: the plan under $tool_floor must now be empty, the tool's metadata must read,
# its console scripts must exist, `uv pip check` must pass when it passed before
# ($check_before), and the tool's smoke command must pass when it passed before
# ($smoke_before is 0; empty when the tool has none). Prints the first problem and returns 1.
verify_env() {
  local out scripts s
  if ! plan_env "$tool_floor" "${reqs[@]}"; then echo "re-plan failed: $PLAN_ERR"; return 1; fi
  if [ -n "$PLAN_CHANGES" ]; then
    echo "re-plan under the same floor is not empty: $(printf '%s' "$PLAN_CHANGES" | head -3 | tr '\t\n' ' ')"
    return 1
  fi
  if ! out=$(env_version "$py" "$pkg"); then echo "metadata of $pkg unreadable: $(printf '%s' "$out" | tail -1)"; return 1; fi
  scripts=$("$py" -I -c 'import importlib.metadata as m, sys
for e in m.distribution(sys.argv[1]).entry_points:
    if e.group == "console_scripts": print(e.name)' "$pkg" 2>&1) || { echo "entry points of $pkg unreadable: $(printf '%s' "$scripts" | tail -1)"; return 1; }
  while IFS= read -r s; do
    [ -z "$s" ] && continue
    [ -x "$(dirname "$py")/$s" ] || { echo "console script $s is missing from the venv"; return 1; }
  done <<<"$scripts"
  if [ "$check_before" = 0 ] && ! out=$("$UV" pip check --python "$py" 2>&1); then
    echo "uv pip check failed: $(printf '%s' "$out" | tail -2 | tr '\n' ' ')"; return 1
  fi
  if [ "${smoke_before:-}" = 0 ] && ! out=$(smoke_run); then
    echo "smoke check failed: $name ${SMOKE_ARGV[*]}: $out"; return 1
  fi
  return 0
}

# rollback_env: put the venv back to the pre-upgrade freeze and the manager's record to its
# snapshot. Without the floor: the floor can hide the very versions being restored. `sync`
# also removes packages the upgrade added. Returns 1 unless the freeze is identical.
rollback_env() {
  local after
  env -u UV_EXCLUDE_NEWER timeout 300 "$UV" pip sync --python "$py" "$snap/freeze" >/dev/null 2>&1
  [ -f "$meta" ] && cp -f "$snap/meta" "$meta" 2>/dev/null
  after=$("$UV" pip freeze --python "$py" 2>/dev/null)
  [ "$after" = "$(cat "$snap/freeze")" ]
}

# The unit allows 3600 s in all. No tool starts after PY_ENV_DEADLINE (epoch seconds;
# tool-update.sh sets one for both passes, else 2000 s from now), so the slowest tool still
# finishes, verify and roll-back included, inside the unit's limit.
: "${PY_ENV_DEADLINE:=$(( $(date +%s) + ${PY_ENV_BUDGET_SECS:-2000} ))}"

# abort_env: a signal arrived while an upgrade was applying. Roll back, say so, exit 143.
abort_env() {
  trap - TERM INT HUP
  if rollback_env; then
    echo "  FAIL: $name upgrade interrupted; rolled back to $cur"
    say "$label upgrade $name was interrupted and rolled back" input
    rm -rf "${snap:?}"
  else
    echo "  FAIL: $name upgrade interrupted; ROLLBACK FAILED, $name is in an unknown state (pre-upgrade freeze: $snap/freeze)"
    say "$label upgrade $name was interrupted and the rollback failed" input
  fi
  exit 143
}

# process_tool: one tool, start to finish. Sets nothing the caller needs but rc and done_list.
process_tool() {
  local tool_floor=$FLOOR held p o n m flag="" deps main_new why major_hold=0 out smoke_before
  [ -x "$py" ] || { echo "$name: $cur — skipped (no interpreter at $py)"; return 0; }

  # Plan exactly what the upgrade would do: the same uv, floor and venv as the apply.
  plan_env "$tool_floor" "${reqs[@]}" || { echo "$name: $cur (target unknown: $PLAN_ERR); leaving in place"; return 0; }
  classify_plan
  if [ -n "$PLAN_MAJOR" ]; then
    # A new major, of the tool or of any dependency, waits MAJOR_AGE_DAYS, as Renovate
    # holds majors: re-plan under the longer floor, which may still move the minors, unless
    # that floor would lower a dependency uploaded inside the window (then the tool waits).
    held=$PLAN_MAJOR
    tool_floor=$MAJOR_FLOOR; major_hold=1
    plan_env "$tool_floor" "${reqs[@]}" || { echo "$name: $cur (target unknown: $PLAN_ERR); leaving in place"; return 0; }
    classify_plan
    while IFS=$'\t' read -r p o n; do
      [ -n "$p" ] || continue
      m=$(plan_field "$PLAN_CHANGES" "$p" 3)
      [ "$m" = "$n" ] && continue
      if [ "$p" = "$(norm "$pkg")" ]; then why="major $n"; else why="major $p $n"; fi
      if [ -z "$PLAN_DOWN" ] && [ -n "$m" ] && [ "$(major "$m")" = "$(major "$n")" ]; then
        # The re-plan still moves into the new major, at an older release: the rest of
        # that major is then a minor or patch, which a later run takes under the ordinary
        # floor. With PLAN_DOWN set the tool is left alone below, so nothing enters.
        echo "$name: $why: under the $MAJOR_AGE_DAYS-day floor the plan takes $m, and $n can follow on a later run"
      else
        echo "$name: $why held until $MAJOR_AGE_DAYS days old"
      fi
    done <<<"$held"
  fi

  if [ -z "$PLAN_CHANGES" ]; then echo "$name: $cur — current"; return 0; fi
  if [ -n "$PLAN_DOWN" ]; then
    while IFS=$'\t' read -r p o n; do
      [ -n "$p" ] || continue
      if [ "$p" = "$(norm "$pkg")" ]; then
        echo "$name: $cur (newest outside the floor $n) — ahead of floor, leaving alone"
      elif [ "$major_hold" = 1 ]; then
        echo "$name: $cur — a held major widens the floor to $MAJOR_AGE_DAYS days, which would lower dependency $p $o to $n; leaving the whole tool alone until the major ages or $p does"
      else
        echo "$name: $cur — dependency $p $o is newer than the floor allows ($n), leaving alone"
      fi
    done <<<"$PLAN_DOWN"
    return 0
  fi

  main_new=$(plan_field "$PLAN_CHANGES" "$pkg" 3)
  [ -n "$PLAN_MAJOR" ] && flag=" MAJOR"
  deps=$(deps_text)
  local what="$cur"
  [ -n "$main_new" ] && what="$what -> $main_new$flag"
  [ -n "$deps" ] && what="$what [dependencies: $deps]"

  if [ "$DRY_RUN" != "0" ]; then
    if [ -n "$main_new" ]; then
      echo "WARN $name behind: $cur -> $main_new$flag${deps:+ [dependencies: $deps]} (promote: DRY_RUN=0 $promote $name)"
    else
      echo "WARN $name behind: $cur, dependencies stale: $deps (promote: DRY_RUN=0 $promote $name)"
    fi
    return 0
  fi

  if [ "$(date +%s)" -ge "$PY_ENV_DEADLINE" ]; then
    echo "$name: $what — not started, the run's time budget is spent; the next run continues"
    return 0
  fi
  echo "$name: $what"
  snap=$(mktemp -d) || { echo "  FAIL: no scratch directory for the rollback snapshot"; rc=1; return 0; }
  "$UV" pip freeze --python "$py" >"$snap/freeze" 2>/dev/null || { echo "  FAIL: could not snapshot $name"; rm -rf "${snap:?}"; rc=1; return 0; }
  [ -f "$meta" ] && cp -f "$meta" "$snap/meta"
  check_before=0
  "$UV" pip check --python "$py" >/dev/null 2>&1 || { check_before=1; echo "  WARN $name already fails uv pip check; not held to it after the upgrade"; }

  # A kill (the unit's timeout, a reboot, ^C) lands mid-apply: put the venv back first. The
  # trap is set before the first smoke run, because the snapshot it removes already exists;
  # the venv is untouched then, so abort_env's roll-back is a no-op sync.
  trap 'abort_env' TERM INT HUP
  # The opt-in smoke command runs first on the untouched venv, so a tool that was already
  # broken is not blamed on the upgrade.
  smoke_before=""
  smoke_lookup "$name" "$pkg"
  [ -n "$SMOKE_ERR" ] && echo "  WARN $name: $TOOL_SMOKE_FILE: $SMOKE_ERR; no smoke check"
  if [ ${#SMOKE_ARGV[@]} -gt 0 ]; then
    smoke_secs
    if out=$(smoke_run); then smoke_before=0
    else smoke_before=1; echo "  WARN $name already fails its smoke check (${SMOKE_ARGV[*]}: $out); not held to it after the upgrade"; fi
  fi

  local problem
  if ! out=$(apply_env 2>&1); then
    problem="$label upgrade $name: $(printf '%s' "$out" | tail -3)"
  else
    new=$(env_version "$py" "$pkg")
    expect=${main_new:-$cur}
    if [ "$new" != "$expect" ]; then
      problem="after upgrade $name reports '$new', expected $expect"
    else
      problem=$(verify_env) || true
      [ -n "$problem" ] && problem="verification of $name failed: $problem"
    fi
  fi
  trap - TERM INT HUP

  if [ -n "$problem" ]; then
    if rollback_env; then
      echo "  FAIL: $problem; rolled back to $cur"
      say "$label upgrade $name FAILED and was rolled back ($problem)" input
    else
      echo "  FAIL: $problem; ROLLBACK FAILED, $name is in an unknown state (pre-upgrade freeze: $snap/freeze)"
      say "$label upgrade $name FAILED and the rollback failed ($problem)" input
      rc=1; return 0
    fi
    rc=1; rm -rf "${snap:?}"; return 0
  fi
  # An optional hook: the pass undoes anything the manager recorded that the floor put there.
  if declare -F finish_env >/dev/null; then finish_env || echo "  WARN $name: could not restore the manager's record after the upgrade"; fi
  rm -rf "${snap:?}"
  echo "  UPGRADED $name $cur -> $new$flag${deps:+ [dependencies: $deps]}"
  if [ -n "$main_new" ]; then done_list+=("$name $cur->$new$flag"); else done_list+=("$name dependencies"); fi
  return 0
}
