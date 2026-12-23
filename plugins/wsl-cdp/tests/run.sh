#!/usr/bin/env bash
# wsl-cdp behavioral test runner. Runs every tests/*.test.sh, the Python relay
# test, and the node driver test, then aggregates. Exit 0 iff all pass.
#
# SAFETY: every test uses scratch ports and the DOWN paths only. Nothing here
# starts a Windows browser, writes a firewall/portproxy rule, or touches a live
# bridge. input.e2e.test.mjs starts one throwaway headless Chrome on this
# machine (scratch profile, free port, a page it makes) and kills it at the end;
# it skips when no Chrome or Chromium is installed.
set -uo pipefail
cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" || exit 2
export WSL_CDP_BIN="${WSL_CDP_BIN:-$(cd .. && pwd)/wsl-cdp}"

# The tab verbs keep records under the state directory. Point every test at a
# scratch one, so nothing here can write into (or sweep from) the real
# ~/.local/state/wsl-cdp of the machine the suite runs on.
WSL_CDP_STATE="$(mktemp -d "${TMPDIR:-/tmp}/wslcdp-state.XXXXXX")" || exit 2
export WSL_CDP_STATE
trap 'rm -rf "${WSL_CDP_STATE:?}"' EXIT

fail=0
run(){ printf '\n== %s ==\n' "$1"; shift; "$@" || fail=1; }

shopt -s nullglob
for t in ./*.test.sh; do
  run "${t#./}" bash "$t"
done

if command -v python3 >/dev/null 2>&1 && [ -f ./forward.test.py ]; then
  run "forward.test.py" python3 ./forward.test.py
else
  printf '\n(skip forward.test.py: python3 not found)\n'
fi

if command -v node >/dev/null 2>&1 && [ -f ./drive.test.mjs ]; then
  nv="$(node --version 2>/dev/null | tr -dc '0-9.' | cut -d. -f1)"
  if [ "${nv:-0}" -ge 22 ] 2>/dev/null; then
    run "drive.test.mjs" node --test ./drive.test.mjs
    run "tabs.test.mjs" node --test ./tabs.test.mjs
    run "discard.test.mjs" node --test ./discard.test.mjs
    run "input.e2e.test.mjs" node --test ./input.e2e.test.mjs
  else
    printf '\n(skip drive.test.mjs: node >=22 required, found %s)\n' "${nv:-none}"
  fi
else
  printf '\n(skip drive.test.mjs: node not found)\n'
fi

printf '\n=====================================\n'
if [ "$fail" -eq 0 ]; then echo "ALL TESTS PASSED"; else echo "TESTS FAILED"; fi
exit "$fail"
