#!/usr/bin/env bash
# Mock-only: fake vastai, fake Nebius helper and fake nebius; no vendor key,
# account or network is used.
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
exec python3 "$ROOT/tests/test_compute_pool.py"
