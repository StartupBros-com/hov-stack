#!/usr/bin/env bash
# Verify settings.json permission rules for hov-search (no live index or archive read).
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
exec python3 "$ROOT/tests/test_hov_search_permissions.py"
