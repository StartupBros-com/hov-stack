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

# Each of the next installs gets a home of its own, so what it is checked
# for cannot have been left there by an earlier one.
run_install HOME="$t/home-old" WSL_CDP_REF=wsl-cdp--v0.3.7
assert_contains "WSL_CDP_REF accepts a release tag" "$(cat "$t/curl.log")" "/repos/StartupBros-com/hov-stack/commits/wsl-cdp--v0.3.7"
# A driver from before 0.4.0 imports no tab module, and that tag has none to fetch.
case "$(cat "$t/curl.log")" in *wsl-cdp-tabs.mjs*) _no "an older driver: the tab module is not asked for" ;; *) _ok "an older driver: the tab module is not asked for" ;; esac
if [ -s "$t/home-old/.local/share/wsl-cdp/wsl-cdp" ] && [ -L "$t/home-old/.local/bin/wsl-cdp" ]; then _ok "an older tag still installs"; else _no "an older tag still installs"; fi
if [ -e "$t/home-old/.local/share/wsl-cdp/wsl-cdp-tabs.mjs" ]; then _no "an older tag installs no tab module"; else _ok "an older tag installs no tab module"; fi

echo "install.sh: the set a 0.4.0 driver needs, and the order it lands in"
# The files land in this order, then the entry link.
landed="wsl-cdp-tabs.mjs wsl-cdp-forward.py wsl-cdp-setup.ps1 wsl-cdp-drive.mjs VERSION wsl-cdp "
run_install HOME="$t/home-new" DRIVE_STUB='import * as tabs from "./wsl-cdp-tabs.mjs";'
log="$(cat "$t/curl.log")"
assert_contains "a driver that imports the tab module gets it" "$log" "/plugins/wsl-cdp/wsl-cdp-tabs.mjs"
assert_contains "VERSION is fetched for the version verb" "$log" "/plugins/wsl-cdp/VERSION"
dest="$t/home-new/.local/share/wsl-cdp"
for f in wsl-cdp wsl-cdp-forward.py wsl-cdp-drive.mjs wsl-cdp-setup.ps1 wsl-cdp-tabs.mjs VERSION; do
  if [ -s "$dest/$f" ]; then _ok "installed: $f"; else _no "installed: $f"; fi
done
order="$(tr '\n' ' ' <"$t/mv.log")"
assert_eq "the module lands before the driver, the CLI last, then the entry link" "${landed}wsl-cdp " "$order"
assert_eq "the entry link points at the installed CLI" "$dest/wsl-cdp" "$(readlink "$t/home-new/.local/bin/wsl-cdp")"
assert_eq "no half-written file is left behind" "" "$(find "$dest" "$t/home-new/.local/bin" -name '.*.new.*' | head -n 1)"
run_install HOME="$t/home-new" DRIVE_STUB='import * as tabs from "./wsl-cdp-tabs.mjs";'
assert_eq "an upgrade lands the files in the same order and leaves a right link alone" "$landed" "$(tr '\n' ' ' <"$t/mv.log")"

echo "install.sh: local mode, from the files beside it"
: >"$t/mv.log"
env MV_LOG="$t/mv.log" HOME="$t/home2" PATH="$t/bin:$PATH" WSL_CDP_PROC_VERSION="$t/proc-version" \
  bash "$HERE/install.sh" --quiet >/dev/null 2>&1
assert_eq "local install exits 0" 0 "$?"
assert_eq "local mode lands the files in the same order" "${landed}wsl-cdp " "$(tr '\n' ' ' <"$t/mv.log")"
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

echo "install.sh --if-older: the plugin's check on every load"
# A copy of the plugin, so its VERSION can be set without touching the repo's.
plug="$t/plug"
mkdir -p "$plug"
for f in install.sh wsl-cdp wsl-cdp-forward.py wsl-cdp-drive.mjs wsl-cdp-setup.ps1 wsl-cdp-tabs.mjs; do cp "$HERE/$f" "$plug/$f"; done
echo 0.9.0 >"$plug/VERSION"
if_older(){ # home [extra flags]: prints the installer's output; MV_LOG records what landed
  local home="$1"; shift
  : >"$t/mv.log"
  env MV_LOG="$t/mv.log" HOME="$home" PATH="$t/bin:$PATH" WSL_CDP_PROC_VERSION="$t/proc-version" NO_COLOR=1 \
    bash "$plug/install.sh" --if-older "$@" 2>&1
}
h="$t/home-if-older"
rt="$h/.local/share/wsl-cdp"
if_older "$h" --quiet >/dev/null
assert_eq "no runtime: it installs" 0.9.0 "$("$h/.local/bin/wsl-cdp" version)"
out="$(if_older "$h")"
assert_eq "the same version: nothing lands" "" "$(cat "$t/mv.log")"
assert_eq "the same version: nothing is printed" "" "$out"
echo 0.4.0 >"$rt/VERSION"
if_older "$h" --quiet >/dev/null
assert_eq "an older runtime is replaced" 0.9.0 "$("$h/.local/bin/wsl-cdp" version)"
echo 0.10.0 >"$rt/VERSION"
out="$(if_older "$h")"
assert_eq "a newer runtime (0.10.0 against 0.9.0, compared as versions) is kept" 0.10.0 "$("$h/.local/bin/wsl-cdp" version)"
assert_eq "a newer runtime: nothing lands" "" "$(cat "$t/mv.log")"
assert_contains "a newer runtime: it says why it left it" "$out" "runtime 0.10.0 is newer than this plugin's 0.9.0"
rm -f "$rt/VERSION"
if_older "$h" --quiet >/dev/null
assert_eq "a runtime that reports unknown is replaced" 0.9.0 "$("$h/.local/bin/wsl-cdp" version)"
printf '%s\n' '#!/usr/bin/env bash' 'echo "usage: wsl-cdp up|open|eval" >&2; exit 2' >"$rt/wsl-cdp"
if_older "$h" --quiet >/dev/null
assert_eq "a runtime with no version command (before 0.4.0) is replaced" 0.9.0 "$("$h/.local/bin/wsl-cdp" version)"
rm -f "$plug/VERSION"
echo 0.4.0 >"$rt/VERSION"
if_older "$h" --quiet >/dev/null
assert_eq "no VERSION beside the installer: a working runtime is kept" 0.4.0 "$("$h/.local/bin/wsl-cdp" version)"

t_summary
