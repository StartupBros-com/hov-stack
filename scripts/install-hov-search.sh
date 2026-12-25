#!/usr/bin/env bash
# install-hov-search.sh — idempotent, content-hashed builder/installer for tools/hov-search.
#
# Hashes Cargo.toml, Cargo.lock, and every src/**/*.rs file plus the installed binary
# so repeated runs skip in milliseconds when up-to-date, and rebuild + atomically
# install ~/.local/bin/hov-search whenever tools/hov-search changes or drifts.
#
# Usage:
#   bash scripts/install-hov-search.sh [--if-stale|--check|--force] [--best-effort]
#                                      [--offline] [--bin PATH] [--state-dir PATH]
#                                      [--repo PATH] [--cargo PATH]
set -euo pipefail

SCRIPT_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
INSTALL_NAME=hov-search
BIN=${HOV_SEARCH_BIN:-$HOME/.local/bin/hov-search}
STATE_DIR=${HOV_SEARCH_STATE_DIR:-${XDG_STATE_HOME:-$HOME/.local/state}/hov-search}
# shellcheck source=scripts/lib/cargo-install.sh
. "$SCRIPT_DIR/lib/cargo-install.sh"
