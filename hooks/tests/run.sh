#!/usr/bin/env bash
# Run the hook test suite. Zero dependencies — uses Node's built-in test runner.
# Exits non-zero if any test fails (CI / pre-push friendly).
set -euo pipefail
cd "$(dirname "$0")"

# Guard tests spawn real hook processes, which load lib/pretooluse-decision and
# therefore emit a seam heartbeat. Left alone those land in the REAL
# ~/.claude/run/hook-seam/, one file per throwaway temp-repo slug — test state
# leaking into the live harness, and unbounded since every run mints new slugs.
# Point the whole suite at a scratch dir. (No `exec`, so the trap can fire.)
CLAUDE_SEAM_DIR="$(mktemp -d)" || exit 1
export CLAUDE_SEAM_DIR
# Trap installed before the second mktemp so a failure there (set -e exits
# immediately) can't strand the seam dir; the alternate expansion drops the
# not-yet-set SANDBOX_HOME instead of tripping set -u.
trap 'rm -rf "$CLAUDE_SEAM_DIR" ${SANDBOX_HOME:+"$SANDBOX_HOME"}' EXIT

# A mise shim for node or python3 cannot survive the HOME override below: from this
# directory (under the real HOME) it finds the real ~/.config/mise/conf.d, looks
# its trust up under the scratch HOME and exits non-zero. Resolve both to real
# binaries first, and cap mise's config walk at the real HOME. Same pin as
# tests/run-claude-tests.sh (pin_real_binaries); keep the two in step.
PIN_BIN="$(mktemp -d)" || exit 1
trap 'rm -rf "$CLAUDE_SEAM_DIR" "$PIN_BIN" ${SANDBOX_HOME:+"$SANDBOX_HOME"}' EXIT
for _name in node python3; do
  _found=$(command -v "$_name" 2>/dev/null) || continue
  case $_found in */shims/*) ;; *) continue ;; esac
  _real=$(mise which "$_name" 2>/dev/null) || continue
  if [ -n "$_real" ] && [ -x "$_real" ] && [ "$_real" != "$_found" ]; then
    ln -sf "$_real" "$PIN_BIN/$_name" && export PATH="$PIN_BIN:$PATH"
  fi
done
export MISE_CEILING_PATHS="${MISE_CEILING_PATHS:-$HOME}"

# Same leak class for $HOME (issue #526): guard denials append papercut records
# under os.homedir(), so a test file that neither spawns through lib/harness
# nor requires it would write them into the REAL ~/.claude/papercuts. The
# harness sandboxes its own users at require time; this catches anything that
# bypasses it. Tests that need a specific home still win — they set env.HOME
# explicitly.
SANDBOX_HOME="$(mktemp -d)" || exit 1
export HOME="$SANDBOX_HOME"
export USERPROFILE="$SANDBOX_HOME"
# And the filesystem root the SessionStart stray-.git heal scans and renames
# under (lib/stray-dot-git.js): never the host's real / and /tmp from a test.
mkdir -p "$SANDBOX_HOME/fs-root"
export STRAY_DOT_GIT_FS_ROOT="$SANDBOX_HOME/fs-root"

RUN_LOG_DIR="$(mktemp -d)" || exit 1
trap 'rm -rf "$CLAUDE_SEAM_DIR" "$PIN_BIN" "$RUN_LOG_DIR" ${SANDBOX_HOME:+"$SANDBOX_HOME"}' EXIT

# Wall-clock timing-sensitive suites run serially in Phase 2 on an idle machine
# so oversubscription on shared CI runners cannot trip unchanged wall bounds
# (#1822). Every other suite runs concurrently in Phase 1.
if [ -n "${HOV_HOOK_TEST_CONCURRENCY:-}" ]; then
  CONC=$HOV_HOOK_TEST_CONCURRENCY
else
  _nproc=$(nproc 2>/dev/null || getconf _NPROCESSORS_ONLN 2>/dev/null || echo 4)
  if [ "$_nproc" -gt 8 ]; then CONC=8; else CONC=$_nproc; fi
fi
case $CONC in ''|*[!0-9]*|0) echo "hooks/tests/run.sh: invalid HOV_HOOK_TEST_CONCURRENCY '$CONC'" >&2; exit 2 ;; esac

shopt -s nullglob
all_files=(./*.test.js)
if [ "${#all_files[@]}" -eq 0 ]; then
  echo "hooks/tests/run.sh: no *.test.js files found" >&2
  exit 1
fi

parallel_files=()
serial_files=()
for f in "${all_files[@]}"; do
  case $f in
    ./agy-guard.test.js | ./gateway-models-refresh.test.js | ./grep-cost-guard.test.js | \
    ./local-statusline.test.js | ./native-hooks-parity.test.js | ./outside-read.test.js | \
    ./papercut-log.test.js | ./peer-loop-guard.test.js | ./perf-guard.test.js | \
    ./pgrep-self-match-guard.test.js | ./verify-on-stop.test.js)
      serial_files+=("$f")
      ;;
    *)
      parallel_files+=("$f")
      ;;
  esac
done

if [ "$CONC" -le 1 ]; then
  node --test --test-concurrency=1 "${all_files[@]}"
elif [ "${#serial_files[@]}" -eq 0 ]; then
  node --test --test-concurrency="$CONC" "${parallel_files[@]}"
elif [ "${#parallel_files[@]}" -eq 0 ]; then
  node --test --test-concurrency=1 "${serial_files[@]}"
else
  set +e
  node --test --test-concurrency="$CONC" "${parallel_files[@]}" 2>&1 | tee "$RUN_LOG_DIR/p1.log"
  p1_rc=${PIPESTATUS[0]}
  node --test --test-concurrency=1 "${serial_files[@]}" 2>&1 | tee "$RUN_LOG_DIR/p2.log"
  p2_rc=${PIPESTATUS[0]}
  set -e
  # Emit one combined summary line so callers that read the final pass/fail
  # totals (e.g. scripts/harness-doctor.sh) see both phases together.
  awk '
    /(^|[[:space:]])(#|ℹ)[[:space:]]+tests[[:space:]]+[0-9]+/   { tests   += $NF }
    /(^|[[:space:]])(#|ℹ)[[:space:]]+pass[[:space:]]+[0-9]+/    { pass    += $NF }
    /(^|[[:space:]])(#|ℹ)[[:space:]]+fail[[:space:]]+[0-9]+/    { fail    += $NF }
    /(^|[[:space:]])(#|ℹ)[[:space:]]+skipped[[:space:]]+[0-9]+/ { skipped += $NF }
    END {
      printf "# hooks/tests/run.sh combined: tests %d pass %d fail %d skipped %d\n", tests, pass, fail, skipped
    }
  ' "$RUN_LOG_DIR/p1.log" "$RUN_LOG_DIR/p2.log"
  if [ "$p1_rc" -ne 0 ] || [ "$p2_rc" -ne 0 ]; then
    exit 1
  fi
fi
