#!/usr/bin/env bash
# Mock-only: uses a fake oracle binary and local fake CDP HTTP server;
# no browser session, Google account, or network call is used.
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
exec python3 "$ROOT/tests/test_deep_think.py"
