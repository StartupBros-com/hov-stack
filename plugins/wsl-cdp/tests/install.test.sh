#!/usr/bin/env bash
# install.sh URL construction, offline: curl is stubbed on PATH and logs every URL it is
# asked for. The installer is copied alone into a scratch dir so it takes the download
# path, not local mode. No network calls.
# shellcheck source=tests/lib.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

echo "install.sh URLs"
t="$(mktemp -d "${TMPDIR:-/tmp}/wslcdp-inst.XXXXXX")" || exit 1
trap 'rm -rf "$t"' EXIT
mkdir -p "$t/bin" "$t/src" "$t/home"
cp "$HERE/install.sh" "$t/src/install.sh"
echo microsoft >"$t/proc-version"
cat >"$t/bin/curl" <<'STUB'
#!/usr/bin/env bash
out=""; url=""
while [ $# -gt 0 ]; do
  case "$1" in -o) out="$2"; shift ;; --connect-timeout|--proxy) shift ;; -*) ;; *) url="$1" ;; esac
  shift
done
printf '%s\n' "$url" >>"$CURL_LOG"
case "$url" in
  https://api.github.com/*) printf '{"sha":"abc123abc123abc123abc123"}' ;;
  */wsl-cdp-drive.mjs) [ -n "$out" ] && echo "${DRIVE_STUB:-stub}" >"$out" ;;
  *) [ -n "$out" ] && echo "stub" >"$out" ;;
esac
exit 0
STUB
chmod +x "$t/bin/curl"
# mv is how each file lands (write, then rename): log the order they land in.
real_mv="$(command -v mv)"
printf '%s\n' '#!/usr/bin/env bash' 'for a in "$@"; do last="$a"; done' 'printf "%s\n" "${last##*/}" >>"$MV_LOG"' "exec $real_mv \"\$@\"" >"$t/bin/mv"
chmod +x "$t/bin/mv"

run_install(){ # extra env assignments are passed as args
  : >"$t/curl.log"; : >"$t/mv.log"
  env CURL_LOG="$t/curl.log" MV_LOG="$t/mv.log" HOME="$t/home" PATH="$t/bin:$PATH" \
    WSL_CDP_PROC_VERSION="$t/proc-version" "$@" bash "$t/src/install.sh" --quiet >/dev/null 2>&1
}

run_install
log="$(cat "$t/curl.log")"
assert_contains "resolves the ref via hov-stack" "$log" "https://api.github.com/repos/StartupBros-com/hov-stack/commits/main"
for f in wsl-cdp wsl-cdp-forward.py wsl-cdp-drive.mjs wsl-cdp-setup.ps1; do
  assert_contains "fetches $f from the plugin subtree" "$log" "https://raw.githubusercontent.com/StartupBros-com/hov-stack/abc123abc123abc123abc123/plugins/wsl-cdp/$f"
done
case "$log" in *StartupBros-com/wsl-cdp*) _no "no URL points at the old repo" ;; *) _ok "no URL points at the old repo" ;; esac

run_install WSL_CDP_REF=wsl-cdp--v0.3.7
assert_contains "WSL_CDP_REF accepts a release tag" "$(cat "$t/curl.log")" "/repos/StartupBros-com/hov-stack/commits/wsl-cdp--v0.3.7"
# A driver from before 0.4.0 imports no tab module, and that tag has none to fetch.
case "$(cat "$t/curl.log")" in *wsl-cdp-tabs.mjs*) _no "an older driver: the tab module is not asked for" ;; *) _ok "an older driver: the tab module is not asked for" ;; esac
if [ -e "$t/home/.local/share/wsl-cdp/wsl-cdp" ]; then _ok "an older tag still installs"; else _no "an older tag still installs"; fi

echo "install.sh: the set a 0.4.0 driver needs, and the order it lands in"
run_install DRIVE_STUB='import * as tabs from "./wsl-cdp-tabs.mjs";'
log="$(cat "$t/curl.log")"
assert_contains "a driver that imports the tab module gets it" "$log" "/plugins/wsl-cdp/wsl-cdp-tabs.mjs"
assert_contains "VERSION is fetched for the version verb" "$log" "/plugins/wsl-cdp/VERSION"
dest="$t/home/.local/share/wsl-cdp"
for f in wsl-cdp wsl-cdp-forward.py wsl-cdp-drive.mjs wsl-cdp-setup.ps1 wsl-cdp-tabs.mjs VERSION; do
  if [ -s "$dest/$f" ]; then _ok "installed: $f"; else _no "installed: $f"; fi
done
order="$(tr '\n' ' ' <"$t/mv.log")"
assert_eq "the module lands before the driver, and the CLI last" \
  "wsl-cdp-tabs.mjs wsl-cdp-forward.py wsl-cdp-setup.ps1 wsl-cdp-drive.mjs VERSION wsl-cdp " "$order"
assert_eq "no half-written file is left behind" "" "$(find "$dest" -name '.*.new.*' | head -n 1)"

echo "install.sh: local mode, from the files beside it"
: >"$t/mv.log"
env MV_LOG="$t/mv.log" HOME="$t/home2" PATH="$t/bin:$PATH" WSL_CDP_PROC_VERSION="$t/proc-version" \
  bash "$HERE/install.sh" --quiet >/dev/null 2>&1
assert_eq "local install exits 0" 0 "$?"
dest="$t/home2/.local/share/wsl-cdp"
for f in wsl-cdp wsl-cdp-forward.py wsl-cdp-drive.mjs wsl-cdp-setup.ps1 wsl-cdp-tabs.mjs VERSION; do
  if cmp -s "$HERE/$f" "$dest/$f"; then _ok "local: $f is the repo's"; else _no "local: $f is the repo's"; fi
done
assert_eq "the installed CLI reports the repo's version" "$(cat "$HERE/VERSION")" "$("$t/home2/.local/bin/wsl-cdp" version)"
if node --check "$dest/wsl-cdp-drive.mjs" 2>/dev/null && (cd "$dest" && node -e 'await import("./wsl-cdp-tabs.mjs")' 2>/dev/null); then
  _ok "the installed driver can load the module it imports"
else
  _no "the installed driver can load the module it imports"
fi

t_summary
