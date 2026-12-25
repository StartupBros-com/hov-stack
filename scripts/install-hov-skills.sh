#!/usr/bin/env bash
# install-hov-skills.sh — idempotent, content-hashed builder/installer for tools/hov-skills.
#
# Hashes Cargo.toml, Cargo.lock, and every src/**/*.rs file plus the installed binary
# so repeated runs skip in milliseconds when up-to-date, and rebuild + atomically
# install ~/.local/bin/hov-skills whenever tools/hov-skills changes or drifts.
#
# Usage:
#   bash scripts/install-hov-skills.sh [--if-stale|--check|--force] [--best-effort]
#                                      [--offline] [--bin PATH] [--state-dir PATH]
#                                      [--repo PATH] [--cargo PATH]
set -euo pipefail

SCRIPT_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
INSTALL_NAME=hov-skills
BIN=${HOV_SKILLS_BIN:-$HOME/.local/bin/hov-skills}
STATE_DIR=${HOV_SKILLS_STATE_DIR:-${XDG_STATE_HOME:-$HOME/.local/state}/hov-skills}
# shellcheck source=scripts/lib/cargo-install.sh
. "$SCRIPT_DIR/lib/cargo-install.sh"
