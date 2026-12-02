#!/usr/bin/env bash
# Exercise the workspace's launchers using disposable local process trees.
set -euo pipefail
cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.."
if [[ $(uname -s) != Linux || ! -x /usr/bin/python3 || ! -x /usr/bin/pidwait ]] ||
    [[ $(/usr/bin/pgrep --version) != *procps* ]]; then
  echo 'SKIP: Linux procps and /usr/bin/python3 required'
  exit 0
fi
exec /usr/bin/python3 -B tests/pgrep-standins-cases.py
