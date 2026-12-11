#!/usr/bin/env bash
# The tab verbs through the bash CLI, end to end against tests/fake-browser.mjs:
# argument checks, the one-line contract of `open` that scripted callers parse,
# the fall back to the plain path, and close/hold/release/gc/read/version. The rules
# themselves are tested in tabs.test.mjs.
# shellcheck source=tests/lib.sh
. "$(dirname "${BASH_SOURCE[0]}")/lib.sh"
CLI="$WSL_CDP_BIN"
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

# argument checks need no browser: exit 2 before any network call
assert_exit "tabs --xml -> 2" 2 "$CLI" tabs --xml
err="$("$CLI" tabs --xml 2>&1)"
assert_contains "tabs names its flags" "$err" "--json --mine --long"
assert_exit "open --bogus URL -> 2" 2 "$CLI" open --bogus https://site.example/
assert_exit "open --new (no URL) -> 2" 2 "$CLI" open --new
assert_exit "read (no URL) -> 2" 2 "$CLI" read
assert_exit "read two URLs -> 2" 2 "$CLI" read https://a.example/ https://b.example/
assert_exit "read --shot (no FILE) -> 2" 2 "$CLI" read https://a.example/ --shot
assert_exit "read --bogus -> 2" 2 "$CLI" read --bogus https://a.example/
assert_exit "close: a first word that is not an id -> 2" 2 "$CLI" close 'zz;rm' ABCD
assert_exit "close '' -> 2" 2 "$CLI" close ''
assert_exit "hold (no ID) -> 2" 2 "$CLI" hold
assert_exit "hold ../x -> 2" 2 "$CLI" hold ../x
assert_exit "release (no ID) -> 2" 2 "$CLI" release
assert_exit "release --after 60 (no ID) -> 2" 2 "$CLI" release --after 60
assert_exit "release ../x -> 2" 2 "$CLI" release ../x
assert_exit "release ID --after soon -> 2" 2 "$CLI" release ABCD --after soon
assert_exit "release ID --after (no value) -> 2" 2 "$CLI" release ABCD --after
assert_exit "release ID --after=1234567890 -> 2" 2 "$CLI" release ABCD --after=1234567890
assert_exit "release ID --bogus -> 2" 2 "$CLI" release ABCD --bogus
assert_exit "gc --bogus -> 2" 2 "$CLI" gc --bogus
assert_exit "gc positional -> 2" 2 "$CLI" gc stray
assert_exit "version extra arg -> 2" 2 "$CLI" version extra
assert_eq "version prints the VERSION file" "$(cat "$HERE/../VERSION")" "$("$CLI" version)"

nv="$(node --version 2>/dev/null | tr -dc '0-9.' | cut -d. -f1)"
if ! [ "${nv:-0}" -ge 22 ] 2>/dev/null; then
  echo "  (skip the end-to-end half: node >=22 required, found ${nv:-none})"
  t_summary; exit $?
fi

t="$(mktemp -d "${TMPDIR:-/tmp}/wslcdp-tabs.XXXXXX")" || exit 1
node "$HERE/fake-browser.mjs" >"$t/port" 2>"$t/fake.err" &
fake=$!
trap 'kill "$fake" 2>/dev/null; rm -rf "$t"' EXIT
for _ in $(seq 1 50); do [ -s "$t/port" ] && break; sleep 0.1; done
port="$(cat "$t/port")"
[ -n "$port" ] || { _no "fake browser did not start: $(cat "$t/fake.err")"; t_summary; exit 1; }

# Each call names its own owner, state directory and moment. The ambient shell
# may or may not carry an agent session id, and the result must not depend on it.
NOW=1800000000
cli() { # seconds-from-NOW args...
  local at="$1"; shift
  env -u CLAUDE_CODE_SESSION_ID -u CLAUDE_PID -u WSL_CDP_TAB_SAVE_IDLE -u WSL_CDP_TAB_HOLD -u WSL_CDP_TAB_SIGNIN \
    WSL_CDP_SESSIONS_DIR= WSL_CDP_PORT="$port" WSL_CDP_STATE="$t/state" \
    WSL_CDP_OWNER=sess-sh WSL_CDP_OWNER_PID=$$ WSL_CDP_TAB_SWEEP=0 WSL_CDP_TAB_NOW=$((NOW + at)) "$CLI" "$@"
}
count() { cli 0 tabs | wc -l | tr -d ' '; }
U="https://site.example/board?a=1&b=two words"

# open: one "<id>\t<url>" line on stdout, parsed the way a scripted caller does
out="$(cli 0 open "$U" 2>/dev/null)"
A="$(printf '%s\n' "$out" | tail -n 1 | cut -f1)"
assert_eq "open prints exactly one line" 1 "$(printf '%s\n' "$out" | wc -l | tr -d ' ')"
assert_eq "open's line is <id>\\t<url>, the address intact" "$A	$U" "$out"
assert_eq "one tab is open" 1 "$(count)"

# two opens with an eval between give two distinct ids (a driven tab is never reused)
cli 5 eval '1+1' "$A" >/dev/null
B="$(cli 3600 open "$U" 2>/dev/null | tail -n 1 | cut -f1)"
case "$B" in "$A"|"") _no "a driven tab was handed out again ($A / $B)" ;; *) _ok "open, eval, open -> two distinct ids" ;; esac
note="$(cli 3601 open --new "$U" 2>&1 >/dev/null)"
assert_contains "stacking tabs on one address is said on stderr" "$note" "other tabs on this address"

# a tab that was only read is reused; the line is the same shape
R="$(cli 10 open https://site.example/read-me 2>/dev/null | cut -f1)"
cli 15 text "$R" >/dev/null
before="$(count)"
out="$(cli 900 open https://site.example/read-me 2>/dev/null)"
assert_eq "a read tab is reused: same id, same line" "$R	https://site.example/read-me" "$out"
assert_eq "and no tab was added" "$before" "$(count)"

# tabs: the default listing is unchanged; --mine/--long add the record
assert_contains "tabs lists <id>\\t<url>" "$(cli 0 tabs)" "$R	https://site.example/read-me"
assert_eq "tabs --json is still [{id,url}]" "id,url" "$(cli 0 tabs --json | jq -r '.[0] | keys | join(",")')"
long="$(cli 1000 tabs --mine --long)"
assert_contains "tabs --mine --long shows state and kind" "$long" "$A	sess-sh	mine	driven"

# with no node (and native disabled), open still opens a tab the plain way (no record, no reuse)
mkdir -p "$t/nonode"
for b in bash env curl jq cat tr cut dirname readlink; do ln -sf "$(command -v "$b")" "$t/nonode/$b"; done
out="$(HOV_NATIVE_HOOKS=0 PATH="$t/nonode" cli 2000 open https://site.example/plain 2>/dev/null)"
P="$(printf '%s' "$out" | cut -f1)"
assert_eq "no node: open still prints <id>\\t<url>" "$P	https://site.example/plain" "$out"
if [ -e "$t/state/tabs/$port/$P.json" ]; then _no "no node: a record was written"; else _ok "no node: no record is written"; fi

# a node side that dies before printing falls back to the plain path: a
# broken driver or record store must never cost a caller its tab
mkdir -p "$t/badnode"
for b in bash env curl jq cat tr cut dirname readlink; do ln -sf "$(command -v "$b")" "$t/badnode/$b"; done
printf '%s\n' '#!/usr/bin/env bash' '[ "${1:-}" = --version ] && { echo v22.0.0; exit 0; }' 'echo "node: boom" >&2; exit 1' >"$t/badnode/node"
chmod +x "$t/badnode/node"
n="$(count)"
out="$(HOV_NATIVE_HOOKS=0 PATH="$t/badnode" cli 2001 open https://site.example/plain2 2>/dev/null)"; rc=$?
assert_eq "a dead driver: open still exits 0" 0 "$rc"
assert_contains "a dead driver: the plain path answers" "$out" "	https://site.example/plain2"
assert_eq "a dead driver: exactly one tab was opened" "$((n + 1))" "$(count)"

# close takes several ids; a tab that is already gone is an error, not a silent pass
n="$(count)"
cli 2100 close "$P" "$B" >/dev/null
assert_eq "close ID ID closes both" "$((n - 2))" "$(count)"
assert_exit "close of a tab that is gone -> 1" 1 cli 2101 close "$P"

# the argument shapes the CLI accepted before it took flags and several ids:
# words after the address were ignored, an empty address opened a blank tab,
# and words after the first id were ignored
n="$(count)"
out="$(cli 2200 open https://site.example/extra --background stray 2>/dev/null)"; rc=$?
X1="$(printf '%s' "$out" | cut -f1)"
assert_eq "open URL with stray words after it still exits 0" 0 "$rc"
assert_eq "and opens that address" "$X1	https://site.example/extra" "$out"
out="$(cli 2201 open '' 2>/dev/null)"; rc=$?
X2="$(printf '%s' "$out" | cut -f1)"
assert_eq "open '' still exits 0" 0 "$rc"
assert_eq "and opens one blank tab" "$((n + 2))" "$(count)"
unset_var=""
assert_exit "close ID '' (an unset variable beside the id) -> 0" 0 cli 2202 close "$X2" "$unset_var"
assert_eq "and the tab named is closed" "$((n + 1))" "$(count)"
err="$(cli 2203 close "$X1" 'zz;rm' 2>&1 >/dev/null)"; rc=$?
assert_eq "close ID not-an-id -> 2" 2 "$rc"
assert_contains "it says which word it skipped" "$err" "'zz;rm'"
assert_eq "and the tab named is still closed" "$n" "$(count)"

# read: prints the text, leaves the tab count where it was
n="$(count)"
txt="$(WSL_CDP_READ_SETTLE=1 cli 2200 read https://site.example/article --shot "$t/shot.png" 2>/dev/null)"
assert_eq "read prints the page text" "text of https://site.example/article" "$txt"
assert_eq "read leaves no tab behind" "$n" "$(count)"
assert_eq "read --shot writes the picture" "PNG" "$(cat "$t/shot.png")"
assert_exit "read of a page that will not load -> 1" 1 cli 2201 read https://unreachable.example/

# hold, then gc: the held tab stays, the idle read tab goes, and gc says what it did
H="$(cli 2300 open https://site.example/keep 2>/dev/null | cut -f1)"
cli 2301 text "$H" >/dev/null
assert_contains "hold marks the tab" "$(cli 2302 hold "$H")" "$H	held"
n="$(count)"
dry="$(cli 9000 gc --dry-run 2>&1)"
assert_contains "gc --dry-run names what it would close" "$dry" "would close	$R	only read"
assert_eq "gc --dry-run closes nothing" "$n" "$(count)"
gc="$(cli 9000 gc 2>&1)"
assert_contains "gc closes the idle read tab" "$gc" "closed	$R	only read"
assert_contains "gc reports the totals" "$gc" "recorded"
left="$(cli 0 tabs)"
assert_contains "the held tab is still open" "$left" "$H"
case "$left" in *"$R"*) _no "the idle read tab is still open" ;; *) _ok "the idle read tab is gone" ;; esac
assert_contains "the close is logged" "$(cat "$t/state/tabs.log")" "closed	$R	sess-sh	only read"
late="$(cli 9100 text "$R" 2>&1)"
assert_contains "the session that comes back is told where its tab went" "$late" "wsl-cdp closed it"

# release: a held page whose content is saved goes once it has sat unused that long
T="$(cli 9200 open 'https://chat.example/?temporary-chat=true' 2>/dev/null | cut -f1)"
cli 9201 eval 1 "$T" >/dev/null
cli 9202 open https://site.example/front >/dev/null 2>&1
assert_contains "release marks the tab" "$(cli 9203 release "$T" --after 60)" "$T	released"
assert_contains "gc leaves it inside its window" "$(cli 9250 gc 2>&1)" "recorded"
assert_contains "the released tab is still open" "$(cli 0 tabs)" "$T"
gc="$(cli 9300 gc 2>&1)"
assert_contains "gc closes the released tab once unused that long" "$gc" "closed	$T	released, unused for"
case "$(cli 0 tabs)" in *"$T"*) _no "the released tab is gone" ;; *) _ok "the released tab is gone" ;; esac

t_summary
