#!/usr/bin/env bash
# The Product Video hosted suite requires both tools; missing tools otherwise
# silently skip the real media regressions. Use the signed runner distro package.
set -euo pipefail

if ! command -v ffmpeg >/dev/null || ! command -v ffprobe >/dev/null; then
  sudo apt-get update -q
  sudo apt-get install -y --no-install-recommends ffmpeg
fi
ffmpeg -version
ffprobe -version
