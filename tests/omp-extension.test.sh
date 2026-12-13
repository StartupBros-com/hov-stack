#!/usr/bin/env bash
# hov-stack's omp extension (omp/extension/) under the stack runner: the guard shim judged by the
# real hooks in a scratch HOME, the tool map against omp 19.4.11's tools, and the eval sh()
# extractor. The suites are node:test files; omp itself runs them under bun, so they run under
# both when bun is on PATH (CI has node only).
#
# The dcg cases need the pinned dcg. DCG_BIN names one; otherwise a dcg on PATH is used, and
# failing that the pinned release is installed into a temporary home as tests/dcg.test.sh does
# (network and minisign, as the installer needs). The suite never passes without dcg.
set -euo pipefail

REPO=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)
tmp_base=${TMPDIR:-/tmp}
work=$(mktemp -d "${tmp_base%/}/omp-extension.XXXXXX") || exit 1
cleanup() {
    case "$work" in
        "${tmp_base%/}"/omp-extension.*) rm -rf -- "$work" ;;
    esac
}
trap cleanup EXIT

if [ -z "${DCG_BIN:-}" ]; then
    if command -v dcg >/dev/null 2>&1; then
        DCG_BIN=$(readlink -f "$(command -v dcg)")
    else
        echo "== installing the pinned dcg for the guard cases"
        bash "$REPO/dcg/install.sh" --home "$work/dcg-home"
        DCG_BIN="$work/dcg-home/.local/bin/dcg"
    fi
fi
[ -x "$DCG_BIN" ] || { echo "FAIL: no dcg at $DCG_BIN" >&2; exit 1; }
export DCG_BIN
export OMP_TEST_TMP="$work"

suites=(
    "$REPO/omp/extension/test/eval-sh.test.ts"
    "$REPO/omp/extension/test/tool-map.test.ts"
    "$REPO/omp/extension/test/guards.test.ts"
    "$REPO/omp/extension/test/hooks-and-memory.test.ts"
    "$REPO/omp/extension/test/mods.test.ts"
    "$REPO/omp/extension/test/fleet-and-result.test.ts"
    "$REPO/omp/extension/test/workflow-and-schedule.test.ts"
)

echo "== node $(node --version)"
node --experimental-strip-types --no-warnings --test "${suites[@]}"

if command -v bun >/dev/null 2>&1; then
    echo "== bun $(bun --version)"
    (cd "$REPO" && bun test omp/extension/test)
else
    echo "== bun is not on PATH; the node run above covers the suites"
fi
echo "PASS: omp extension suites"
