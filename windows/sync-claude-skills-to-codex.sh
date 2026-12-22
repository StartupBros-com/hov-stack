#!/usr/bin/env bash
# Expose the curated WSL Claude workflows to the Windows Codex app.
set -euo pipefail

HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
SCRIPT=$HERE/sync-claude-skills-to-codex.ps1
DISTRO=${WSL_DISTRO_NAME:-Ubuntu}
WSL_USER=$(id -un)

if command -v pwsh.exe >/dev/null 2>&1; then
  POWERSHELL=pwsh.exe
elif command -v powershell.exe >/dev/null 2>&1; then
  POWERSHELL=powershell.exe
else
  echo "sync-codex-skills: Windows PowerShell is unavailable; run this from WSL on Windows" >&2
  exit 1
fi

"$POWERSHELL" -NoLogo -NoProfile -NonInteractive -ExecutionPolicy Bypass \
  -File "$(wslpath -w "$SCRIPT")" \
  -WslDistro "$DISTRO" \
  -WslUser "$WSL_USER" \
  "$@"
