#!/usr/bin/env bash
# update-skills.sh — weekly refresh of `skills`-CLI-installed skill packs (e.g. mattpocock/skills)
# to their latest upstream versions. Updates ONLY the curated subset already installed via
# `skills add` — it does NOT re-add unselected skills, so it preserves your curation.
# Scheduled by skills-update.timer (Sunday 04:30); inspect with `journalctl -u skills-update.service`.
# Manual run: ~/.local/bin/update-skills.sh
#
# node/npx are mise-managed, so resolve them robustly (the service has no interactive shell activation).
set -uo pipefail
# It takes no arguments. Without this, any argument (an agent's --help) started a real update.
if [ "$#" -ne 0 ]; then
  echo 'usage: update-skills.sh   (no arguments; it updates every globally installed skill now)' >&2
  exit 2
fi
export PATH="$HOME/.local/bin:$PATH"

SELF=$(readlink -f "${BASH_SOURCE[0]}")
SCRIPT_DIR=$(dirname "$SELF")
SKILLS_CLI_UPSTREAM=${HOV_SKILLS_CLI_UPSTREAM:-$HOME/.local/share/skills-cli-upstream}

# When this host keeps skills-cli packs in an immutable upstream home, run
# `npx skills update -g` against that isolated HOME (preserving mise/node on
# PATH) and re-project via hov-skills compile.
if [ "${SKILLS_UPDATE_LEGACY:-0}" != 1 ] \
  && [ -f "$SKILLS_CLI_UPSTREAM/.agents/.skill-lock.json" ] \
  && [ -x "${HOV_SKILLS_BIN:-$HOME/.local/bin/hov-skills}" ] \
  && [ -x "$SCRIPT_DIR/hov-skills-run.sh" ]; then
  NODE_BIN=""
  NPX_PATH=$(command -v npx 2>/dev/null || true)
  # A mise shim re-reads trust state under $HOME/.local/state/mise, which breaks
  # when HOME is redirected to SKILLS_CLI_UPSTREAM (non-TTY exits 1 "not trusted").
  # Always resolve past mise/shims to the real node/npx binary directory.
  if [ -z "$NPX_PATH" ] || [[ "$NPX_PATH" == *"/mise/shims/"* ]]; then
    if command -v mise >/dev/null 2>&1; then
      NODE_PATH=$(mise which node 2>/dev/null || true)
      [ -n "$NODE_PATH" ] && NODE_BIN=$(dirname "$NODE_PATH")
    fi
    if [ -z "$NODE_BIN" ] && [ -d "$HOME/.local/share/mise/installs/node" ]; then
      NODE_BIN="$(find "$HOME/.local/share/mise/installs/node" -maxdepth 2 -type d -name bin 2>/dev/null | sort -V | tail -1 || true)"
    fi
  fi
  env HOME="$SKILLS_CLI_UPSTREAM" npm_config_cache="${npm_config_cache:-$HOME/.npm}" PATH="${NODE_BIN:+$NODE_BIN:}$PATH" npx -y skills@latest update -g
  rc=$?
  if [ "$rc" -eq 0 ]; then
    "$SCRIPT_DIR/hov-skills-run.sh" compile
    rc=$?
  fi
  exit "$rc"
fi

if command -v mise >/dev/null 2>&1; then
  exec mise exec -- npx -y skills@latest update -g
fi

# Fallback: newest mise-installed node bin on PATH
NODE_BIN=""
if [ -d "$HOME/.local/share/mise/installs/node" ]; then
  NODE_BIN="$(find "$HOME/.local/share/mise/installs/node" -maxdepth 2 -type d -name bin 2>/dev/null | sort -V | tail -1 || true)"
fi
exec env PATH="${NODE_BIN}:$PATH" npx -y skills@latest update -g
