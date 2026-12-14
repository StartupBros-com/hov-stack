#!/usr/bin/env bash
# open-deliverable.test.sh — the cross-platform opener resolves the right branch and URL
# without launching anything (--print), and fails loudly on bad input.
#
# WHY THIS EXISTS
#   Two skills ended with `open <file>` and, under Claude Code's BROWSER=true, showed the
#   operator nothing while exiting 0 (dotfiles #908). The opener is the one place per-host
#   logic lives; if its branch detection or URL shape regresses, every deliverable-producing
#   skill regresses with it. Everything here runs with --print or launches a fake browser
#   script, so CI never opens a browser. The real WSL and macOS launches are not exercised by
#   CI (ubuntu runner, no display): run this file by hand on those hosts before trusting a
#   change to their branches. The WSL interop cases (22-29) stand in a fake binfmt_misc table
#   and run on any host; those that would start a fake .exe run off WSL only (see case 22's note).
set -uo pipefail

SELF=$(readlink -f "${BASH_SOURCE[0]}")
BIN=$(cd -P "$(dirname "$SELF")/.." && pwd)/bin/open-deliverable
[ -x "$BIN" ] || { echo "FAIL: $BIN missing or not executable"; exit 1; }

pass=0; fail=0
ok()   { pass=$((pass+1)); }
bad()  { fail=$((fail+1)); echo "FAIL: $*"; }

tmp=$(mktemp -d /tmp/open-deliverable-test.XXXXXX) || exit 1
trap 'rm -rf "$tmp"' EXIT
printf '<!doctype html><title>t</title>\n' > "$tmp/page.html"
on_wsl=0
if [ -n "${WSL_DISTRO_NAME:-}" ] || grep -qi microsoft /proc/version 2>/dev/null; then on_wsl=1; fi

# 1. --print on a real file: exit 0 (viewer host) or 3 (headless), names the file, launches nothing.
out=$("$BIN" --print "$tmp/page.html" 2>&1); rc=$?
{ [ "$rc" -eq 0 ] || [ "$rc" -eq 3 ]; } && ok || bad "print on file: rc=$rc out=$out"
grep -Eq '(would open: |no viewer on this host)' <<<"$out" && ok || bad "print on file: no branch line: $out"
grep -Fq 'page.html' <<<"$out" && ok || bad "print on file: path missing: $out"

# 2. --print on an http URL passes it through untouched.
out=$("$BIN" --print 'https://example.com/a?b=1' 2>&1); rc=$?
{ [ "$rc" -eq 0 ] || [ "$rc" -eq 3 ]; } && grep -Fq 'https://example.com/a?b=1' <<<"$out" && ok || bad "print on url: rc=$rc out=$out"

# 3. Missing file: exit 2, says so.
out=$("$BIN" --print "$tmp/nope.html" 2>&1); rc=$?
[ "$rc" -eq 2 ] && grep -Fq 'no such file' <<<"$out" && ok || bad "missing file: rc=$rc out=$out"

# 4. No argument: exit 2 with usage.
out=$("$BIN" 2>&1); rc=$?
[ "$rc" -eq 2 ] && grep -Fq 'usage' <<<"$out" && ok || bad "no arg: rc=$rc out=$out"

# 5. DELIVERABLE_BROWSER override is honoured on every host, headless included: an executable
#    override means --print reports it and the exit is 0, never 3.
out=$(DELIVERABLE_BROWSER=/bin/true "$BIN" --print "$tmp/page.html" 2>&1); rc=$?
[ "$rc" -eq 0 ] && grep -Fq 'true' <<<"$out" && ok || bad "override: rc=$rc out=$out"

# 6. WSL branch shape: the URL must use the wsl.localhost form, never file:///.
if [ "$on_wsl" = 1 ]; then
  out=$("$BIN" --print "$tmp/page.html" 2>&1)
  grep -Fq 'file://wsl.localhost/' <<<"$out" && ok || bad "wsl url shape: $out"
  grep -Fq 'file:///' <<<"$out" && bad "wsl branch leaked a file:/// url: $out" || ok
fi

# 7. --help prints the usage header and exits 0.
out=$("$BIN" --help 2>&1); rc=$?
[ "$rc" -eq 0 ] && grep -Fq 'open-deliverable' <<<"$out" && ok || bad "help: rc=$rc"

# 8. Path characters that break URLs are percent-encoded: space, '#', '?', '%'.
mkdir -p "$tmp/with space" && printf '<!doctype html>\n' > "$tmp/with space/p#q?r%s.html"
out=$("$BIN" --print "$tmp/with space/p#q?r%s.html" 2>&1); rc=$?
{ [ "$rc" -eq 0 ] || [ "$rc" -eq 3 ]; } && ok || bad "special path: rc=$rc out=$out"
grep -Fq 'with%20space/p%23q%3Fr%25s.html' <<<"$out" && ok || bad "special chars not encoded: $out"

# 9. A file:// URL naming a local file is treated as that file (so the WSL rewrite applies).
out=$("$BIN" --print "file://$tmp/page.html" 2>&1); rc=$?
{ [ "$rc" -eq 0 ] || [ "$rc" -eq 3 ]; } && ok || bad "file url: rc=$rc out=$out"
if [ "$on_wsl" = 1 ]; then
  grep -Fq 'file://wsl.localhost/' <<<"$out" && ok || bad "file url not rewritten on wsl: $out"
else
  grep -Fq 'page.html' <<<"$out" && ok || bad "file url lost the path: $out"
fi

# 10. A file:// URL naming a missing file exits 2 like any missing path.
out=$("$BIN" --print "file://$tmp/absent.html" 2>&1); rc=$?
[ "$rc" -eq 2 ] && ok || bad "file url to missing path: rc=$rc out=$out"

# ---- Markdown is rendered before it opens -------------------------------------------------
# WHY: from 2026-10-19 agents wrote most reports as .md and the opener handed the raw text to
# the browser (383 .md launches against 221 .html by 2026-11-25). The page it renders now is
# the floor under every report, so these cases read the page itself, not only the printed line.
REPO=$(cd -P "$(dirname "$SELF")/.." && pwd)
export XDG_CACHE_HOME="$tmp/cache"
mkdir -p "$tmp/docs/img"
printf 'x' > "$tmp/docs/img/a.png"
cat > "$tmp/docs/report.md" <<'MD'
---
title: fixture
owner: nobody
---
# Fixture report

Lead line.

## Findings

| What | Verdict |
|---|---|
| one | right |

- [x] shipped
- [ ] pending

> [!WARNING]
> Mind the gap.

<script>alert(1)</script> and <b>bold</b>

![chart](img/a.png) and [next](other.md#part) and [site](https://example.com/)

## Findings

```mermaid
graph TD; A-->B
```
MD

page_of() { sed -n 's/^would open: \(.*\) via .*$/\1/p; s/^no viewer on this host[^:]*: \([^ ]*\).*$/\1/p' <<<"$1" | head -1; }
local_path() {
  local u=$1
  u=${u#file://wsl.localhost/}; [ "$u" != "$1" ] && u=/${u#*/}
  u=${u#file://}
  printf '%b' "${u//%/\\x}"
}

if command -v node >/dev/null 2>&1; then
  # 11. A .md opens as a rendered page, and the line still names the source for anyone counting
  #     what was shown (the census that found the regression reads these lines).
  out=$("$BIN" --print "$tmp/docs/report.md" 2>&1); rc=$?
  { [ "$rc" -eq 0 ] || [ "$rc" -eq 3 ]; } && ok || bad "md print: rc=$rc out=$out"
  grep -Fq "(rendered from $tmp/docs/report.md)" <<<"$out" && ok || bad "md print: source not named: $out"
  page=$(local_path "$(page_of "$out")")
  case $page in "$tmp/cache/hov-stack/deliverables/report.md."*.html) ok ;; *) bad "md page not in the cache: $page ($out)" ;; esac
  [ -s "$page" ] && ok || bad "md page missing: $page"
  html=$(cat "$page" 2>/dev/null)

  # 12. Structure a reader needs: title, table, outline anchors, task boxes, callout.
  grep -Fq '<title>Fixture report</title>' <<<"$html" && ok || bad "md page: title"
  grep -Fq '<div class="table-wrap"><table>' <<<"$html" && ok || bad "md page: table"
  grep -Fq '<h2 id="findings">' <<<"$html" && grep -Fq '<h2 id="findings-1">' <<<"$html" && ok || bad "md page: duplicate headings need distinct ids"
  grep -Fq 'class="task task-done"' <<<"$html" && grep -Fq 'class="task"' <<<"$html" && ok || bad "md page: task list"
  grep -Fq 'callout callout-warning' <<<"$html" && ok || bad "md page: callout"
  grep -Fq 'Diagram source (Mermaid)' <<<"$html" && ok || bad "md page: mermaid fence label"

  # 13. Quoted web content cannot act: raw HTML is text, the page has no script and a policy
  #     that allows none, and a remote image cannot load.
  grep -Fq '&lt;script&gt;alert(1)&lt;/script&gt;' <<<"$html" && ok || bad "md page: raw html not escaped"
  grep -Fqi '<script' <<<"$html" && bad "md page carries a script element" || ok
  grep -Fq "default-src 'none'; img-src data: file:; style-src 'unsafe-inline'" <<<"$html" && ok || bad "md page: content security policy"

  # 14. Front matter is not rendered as a rule and a paragraph.
  grep -Fq '<details class="front-matter">' <<<"$html" && ok || bad "md page: front matter block"
  grep -Fq '<p>title: fixture' <<<"$html" && bad "md page: front matter leaked into the body" || ok

  # 15. The page lives in the cache, so a relative reference must point back at the source folder.
  grep -Eq "src=\"file://[^\"]*$tmp/docs/img/a\.png\"" <<<"$html" && ok || bad "md page: relative image not rewritten"
  grep -Eq "href=\"file://[^\"]*$tmp/docs/other\.md#part\"" <<<"$html" && ok || bad "md page: relative link not rewritten"
  grep -Fq 'href="https://example.com/" rel="noopener noreferrer"' <<<"$html" && ok || bad "md page: external link"

  # 16. An edited source is never shown stale: the page is rewritten on every open.
  printf '\nSecond edition marker.\n' >> "$tmp/docs/report.md"
  "$BIN" --print "$tmp/docs/report.md" >/dev/null 2>&1
  grep -Fq 'Second edition marker.' "$page" && ok || bad "md page not re-rendered after an edit"
else
  echo "skip: node not on PATH, rendered-page cases 11-16 not run" >&2
fi

# 17. --raw, DELIVERABLE_RAW=1 and non-Markdown files open unchanged.
out=$("$BIN" --print --raw "$tmp/docs/report.md" 2>&1)
grep -Fq 'report.md' <<<"$out" && ! grep -Fq 'rendered from' <<<"$out" && ok || bad "--raw still rendered: $out"
out=$(DELIVERABLE_RAW=1 "$BIN" --print "$tmp/docs/report.md" 2>&1)
grep -Fq 'rendered from' <<<"$out" && bad "DELIVERABLE_RAW=1 still rendered: $out" || ok
out=$("$BIN" --print "$tmp/page.html" 2>&1)
grep -Fq 'rendered from' <<<"$out" && bad "html was rendered: $out" || ok

# 18. Extension match ignores case and covers .markdown.
cp "$tmp/docs/report.md" "$tmp/docs/UPPER.MD"; cp "$tmp/docs/report.md" "$tmp/docs/long.markdown"
out=$("$BIN" --print "$tmp/docs/UPPER.MD" 2>&1); grep -Fq 'rendered from' <<<"$out" && ok || bad ".MD not rendered: $out"
out=$("$BIN" --print "$tmp/docs/long.markdown" 2>&1); grep -Fq 'rendered from' <<<"$out" && ok || bad ".markdown not rendered: $out"

# 19. Without the renderer (a bare copy of the script, as on a host with no checkout or no
#     node) the text still opens as an escaped page, never as a download or a script.
mkdir -p "$tmp/alone/bin" && cp "$BIN" "$tmp/alone/bin/open-deliverable"
out=$("$tmp/alone/bin/open-deliverable" --print "$tmp/docs/report.md" 2>&1); rc=$?
{ [ "$rc" -eq 0 ] || [ "$rc" -eq 3 ]; } && grep -Fq 'showing plain text' <<<"$out" && ok || bad "fallback: rc=$rc out=$out"
page=$(local_path "$(page_of "$(grep -v 'showing plain text' <<<"$out")")")
grep -Fq '&lt;script&gt;alert(1)&lt;/script&gt;' "$page" 2>/dev/null && ok || bad "fallback page did not escape html: $page"
grep -Fqi '<script' "$page" 2>/dev/null && bad "fallback page carries a script element" || ok

# 20. No writable cache: the source opens as before instead of the open failing.
out=$(XDG_CACHE_HOME=/proc/nope "$BIN" --print "$tmp/docs/report.md" 2>&1); rc=$?
{ [ "$rc" -eq 0 ] || [ "$rc" -eq 3 ]; } && grep -Fq 'report.md' <<<"$out" && ! grep -Fq 'rendered from' <<<"$out" && ok || bad "unwritable cache: rc=$rc out=$out"

# 21. The vendored parser is the build recorded in UPSTREAM.md (a silent swap is a supply-chain
#     change, so it has to show up as an edit to that record).
want=$(sed -n 's/^sha256: `\([0-9a-f]\{64\}\)`.*/\1/p' "$REPO/lib/vendor/markdown-it/UPSTREAM.md" | head -1)
got=$( { sha256sum "$REPO/lib/vendor/markdown-it/markdown-it.umd.min.js" 2>/dev/null || shasum -a 256 "$REPO/lib/vendor/markdown-it/markdown-it.umd.min.js"; } | cut -d' ' -f1)
[ -n "$want" ] && [ "$want" = "$got" ] && ok || bad "vendored markdown-it hash: recorded=$want actual=$got"

# ---- In WSL, a Windows browser is not started when Windows programs cannot run -------------
# WHY: from 2026-10-02 to 10-06 the WSLInterop binfmt_misc entry was gone (dotfiles #1643). The
# opener still found brave.exe on the /mnt/c mount, Linux ran it through /bin/sh, and every open
# printed "launched:" with nothing on screen for four days (dotfiles #1646). These cases pretend
# to be WSL (WSL_DISTRO_NAME) over a fake table (WSL_INTEROP_BINFMT_DIR) and fake browsers.
# Each fake writes its arguments to $FAKE_MARK when it runs, so a case can see whether a launch
# happened. The fake Windows browser starts with "MZ" like a real .exe; off WSL, Linux runs it
# through /bin/sh. On a real WSL host it is never used: /init hands any MZ file to Windows,
# which shows an "Unsupported 16-Bit Application" dialog on the operator's screen (seen
# 2026-12-04). There the down cases name no browser, so the opener reaches the real brave.exe
# (or the cmd.exe fallback) and the check under test stops it; the launch case runs off WSL only.
fake_table() { # fake_table <status|absent> [name=enabled|disabled]...
  local st=$1 kv; shift
  rm -rf "$tmp/binfmt"; mkdir -p "$tmp/binfmt"
  [ "$st" = absent ] || printf '%s\n' "$st" > "$tmp/binfmt/status"
  for kv in "$@"; do printf '%s\ninterpreter /init\nflags: PF\n' "${kv#*=}" > "$tmp/binfmt/${kv%%=*}"; done
}
cat > "$tmp/fakebrave.exe" <<'EOF'
MZ=1; printf '%s\n' "$@" > "$FAKE_MARK"
EOF
printf '#!/bin/sh\nprintf "%%s\\n" "$@" > "$FAKE_MARK"\n' > "$tmp/linux-browser"
chmod +x "$tmp/fakebrave.exe" "$tmp/linux-browser"
winfake="$tmp/fakebrave.exe"
[ "$on_wsl" = 1 ] && winfake=""
mark="$tmp/launch-mark"
printf '6.6.87.2-microsoft-standard-WSL2\n' > "$tmp/osrelease-wsl2"
printf '4.4.0-19041-Microsoft\n' > "$tmp/osrelease-wsl1"
osr=$tmp/osrelease-wsl2
wsl_open() { # wsl_open <browser or ""> <target>: run the opener as WSL over the fake table
  rm -f "$mark"
  WSL_DISTRO_NAME=Fake WSL_INTEROP_BINFMT_DIR="$tmp/binfmt" WSL_INTEROP_OSRELEASE="$osr" \
    DELIVERABLE_BROWSER="$1" FAKE_MARK="$mark" "$BIN" "$2" >"$tmp/out" 2>"$tmp/err"
}
marked() { local _; for _ in $(seq 30); do [ -s "$mark" ] && return 0; sleep 0.1; done; return 1; }
not_marked() { sleep 0.5; [ ! -e "$mark" ]; }

# 22. Interop down (no entry): exit 3, "not shown" with the reason and the restore command,
#     the path on stdout for the caller to report, and no launch.
fake_table enabled
wsl_open "$winfake" "$tmp/page.html"; rc=$?
[ "$rc" -eq 3 ] && ok || bad "interop down: rc=$rc out=$(cat "$tmp/out") err=$(cat "$tmp/err")"
grep -Fq "open-deliverable: not shown: Windows programs cannot start from this WSL session (no enabled entry in $tmp/binfmt hands them to /init; WSLInterop is missing or off)" "$tmp/err" && ok || bad "interop down: no reason line: $(cat "$tmp/err")"
grep -Fq 'sudo systemctl restart systemd-binfmt.service' "$tmp/err" && ok || bad "interop down: no restore command: $(cat "$tmp/err")"
grep -Fq 'file://wsl.localhost/Fake' "$tmp/err" && ok || bad "interop down: page url not named: $(cat "$tmp/err")"
[ "$(cat "$tmp/out")" = "$tmp/page.html" ] && ok || bad "interop down: stdout is not the path: $(cat "$tmp/out")"
grep -Fq 'launched:' "$tmp/out" "$tmp/err" && bad "interop down: still printed launched" || ok
if [ "$on_wsl" = 0 ]; then not_marked && ok || bad "interop down: the browser was started anyway"; fi

# 23. An entry that is present but disabled is down too.
fake_table enabled WSLInterop=disabled
wsl_open "$winfake" "$tmp/page.html"; rc=$?
[ "$rc" -eq 3 ] && grep -Fq 'WSLInterop is missing or off' "$tmp/err" && ok || bad "disabled entry: rc=$rc err=$(cat "$tmp/err")"

# 24. binfmt_misc switched off as a whole, entry or not, is down.
fake_table disabled WSLInterop=enabled
wsl_open "$winfake" "$tmp/page.html"; rc=$?
[ "$rc" -eq 3 ] && grep -Fq "binfmt_misc is switched off: $tmp/binfmt/status says disabled" "$tmp/err" && ok || bad "binfmt off: rc=$rc err=$(cat "$tmp/err")"

# 25. An enabled entry for some other interpreter (this host also registers python3.12) does
#     not start Windows programs: still down.
fake_table enabled
printf 'enabled\ninterpreter /usr/bin/python3.12\nflags: \noffset 0\nmagic cb0d0d0a\n' > "$tmp/binfmt/python3.12"
wsl_open "$winfake" "$tmp/page.html"; rc=$?
[ "$rc" -eq 3 ] && grep -Fq 'WSLInterop is missing or off' "$tmp/err" && ok || bad "other entry only: rc=$rc err=$(cat "$tmp/err")"

# 26. Launches go ahead as before, exit 0, the browser started with the wsl.localhost URL and
#     nothing on stderr, when interop is up under any entry name that hands MZ files to /init,
#     and when the table cannot tell: no table to read, or WSL1 (which needs no binfmt_misc).
#     Off WSL only: on a WSL host each launch would hand the fake MZ file to Windows (see above).
launch_case() { # launch_case <label>: the last wsl_open launched the fake browser
  [ "$rc" -eq 0 ] && grep -Fq 'launched: file://wsl.localhost/Fake' "$tmp/out" && ok || bad "$1: rc=$rc out=$(cat "$tmp/out") err=$(cat "$tmp/err")"
  [ -s "$tmp/err" ] && bad "$1: stderr not empty: $(cat "$tmp/err")" || ok
  marked && grep -Fq 'file://wsl.localhost/Fake' "$mark" && ok || bad "$1: browser not started with the url"
}
if [ "$on_wsl" = 0 ]; then
  for entry in WSLInterop WSLInterop-late WSLInterop-renamed; do
    fake_table enabled "$entry=enabled"
    wsl_open "$tmp/fakebrave.exe" "$tmp/page.html"; rc=$?
    launch_case "interop up ($entry)"
  done
  fake_table absent
  wsl_open "$tmp/fakebrave.exe" "$tmp/page.html"; rc=$?
  launch_case "no table to read"
  fake_table enabled
  osr=$tmp/osrelease-wsl1
  wsl_open "$tmp/fakebrave.exe" "$tmp/page.html"; rc=$?
  osr=$tmp/osrelease-wsl2
  launch_case "WSL1 with an empty table"
else
  echo "skip: case 26 (launches that go ahead) runs off WSL only" >&2
fi

# 27. A Linux browser named in DELIVERABLE_BROWSER needs no interop: it launches even when
#     interop is down.
fake_table enabled
wsl_open "$tmp/linux-browser" "$tmp/page.html"; rc=$?
[ "$rc" -eq 0 ] && grep -Fq 'launched:' "$tmp/out" && ok || bad "linux browser, interop down: rc=$rc err=$(cat "$tmp/err")"
marked && ok || bad "linux browser, interop down: not started"

# 28. A URL target: exit 3, the URL in the message, nothing on stdout (there is no file path).
fake_table enabled
wsl_open "$winfake" 'https://example.com/r'; rc=$?
[ "$rc" -eq 3 ] && grep -Fq 'the page is https://example.com/r' "$tmp/err" && [ ! -s "$tmp/out" ] && ok || bad "url, interop down: rc=$rc out=$(cat "$tmp/out") err=$(cat "$tmp/err")"

# 29. No browser named: on a host without Brave this reaches the cmd.exe fallback, on a WSL host
#     with Brave it reaches brave.exe; both stop before starting anything. --print is unchanged:
#     it still resolves a branch and launches nothing.
fake_table enabled
wsl_open "" "$tmp/page.html"; rc=$?
[ "$rc" -eq 3 ] && grep -Fq 'not shown: Windows programs cannot start' "$tmp/err" && ok || bad "default browser, interop down: rc=$rc err=$(cat "$tmp/err")"
out=$(WSL_DISTRO_NAME=Fake WSL_INTEROP_BINFMT_DIR="$tmp/binfmt" WSL_INTEROP_OSRELEASE="$osr" DELIVERABLE_BROWSER="$tmp/fakebrave.exe" "$BIN" --print "$tmp/page.html" 2>&1); rc=$?
[ "$rc" -eq 0 ] && grep -Fq 'would open: file://wsl.localhost/Fake' <<<"$out" && ok || bad "--print with interop down: rc=$rc out=$out"

# 30. Detached launch survives immediate caller process-group teardown (killpg SIGKILL):
#     the launched process must already have detached into its own session before open-deliverable
#     returns, and a shebang-less POSIX script (ENOEXEC) still runs via /bin/sh fallback.
if command -v python3 >/dev/null 2>&1; then
  printf 'printf "%%s\\n" "$@" > "$FAKE_MARK"\n' > "$tmp/no-shebang"
  chmod +x "$tmp/no-shebang"
  if python3 - "$BIN" "$tmp/linux-browser" "$tmp/no-shebang" "$tmp/page.html" "$tmp" <<'PY'; then
import os, signal, subprocess, sys, time
from pathlib import Path

bin_path, browser, no_shebang, page, tmp = sys.argv[1:6]
tmp_dir = Path(tmp)
for label, exe, trials in (("linux-browser", browser, 25), ("no-shebang", no_shebang, 5)):
    for i in range(trials):
        mark = tmp_dir / f"killpg-{label}-{i}.mark"
        env = {**os.environ, "WSL_DISTRO_NAME": "Fake", "DELIVERABLE_BROWSER": exe, "FAKE_MARK": str(mark)}
        proc = subprocess.Popen(
            [bin_path, page],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            env=env,
            start_new_session=True,
        )
        rc = proc.wait()
        if rc != 0:
            raise SystemExit(f"{label} trial {i} exited {rc}")
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        for _ in range(60):
            if mark.exists() and mark.stat().st_size > 0:
                break
            time.sleep(0.01)
        else:
            raise SystemExit(f"{label} trial {i} lost child to immediate killpg")
PY
    ok
  else
    bad "detached launch did not survive immediate killpg or ENOEXEC fallback failed"
  fi
else
  echo "skip: python3 not on PATH, case 30 (killpg race) not run" >&2
fi

# 31. WSL_INTEROP socket resolution: recover from unset or stale sockets, preserve a live caller
#     socket, and unset a stale socket when no live socket exists.
if command -v python3 >/dev/null 2>&1; then
  mkdir -p "$tmp/wslrun" "$tmp/emptyrun" "$tmp/fakeproc/100" "$tmp/fakeproc/200"
  python3 - "$tmp/wslrun" <<'PY'
import os, socket, sys
d = sys.argv[1]
for name, mtime in (("100_interop", 1000), ("200_interop", 2000), ("999_interop", 3000)):
    p = os.path.join(d, name)
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.bind(p)
    s.close()
    os.utime(p, (mtime, mtime))
PY
  cat > "$tmp/env-browser" <<'EOF'
#!/bin/sh
printf '%s\n' "${WSL_INTEROP-<unset>}" > "$FAKE_MARK"
EOF
  chmod +x "$tmp/env-browser"
  interop_case() {
    local label=$1 sock_dir=$2 want=$3; shift 3
    rm -f "$mark"
    env "$@" WSL_DISTRO_NAME=Fake WSL_INTEROP_SOCKET_DIR="$sock_dir" WSL_INTEROP_PROC_DIR="$tmp/fakeproc" \
      DELIVERABLE_BROWSER="$tmp/env-browser" FAKE_MARK="$mark" "$BIN" "$tmp/page.html" >"$tmp/out" 2>"$tmp/err"
    local rc=$?
    if [ "$rc" -eq 0 ] && marked && [ "$(cat "$mark")" = "$want" ]; then
      ok
    else
      bad "$label: rc=$rc got=$(cat "$mark" 2>/dev/null) want=$want err=$(cat "$tmp/err")"
    fi
  }
  interop_case "unset WSL_INTEROP picks newest live socket" "$tmp/wslrun" "$tmp/wslrun/200_interop" -u WSL_INTEROP
  interop_case "stale WSL_INTEROP replaced by newest live socket" "$tmp/wslrun" "$tmp/wslrun/200_interop" "WSL_INTEROP=$tmp/wslrun/999_interop"
  interop_case "live caller WSL_INTEROP preserved" "$tmp/wslrun" "$tmp/wslrun/100_interop" "WSL_INTEROP=$tmp/wslrun/100_interop"
  interop_case "stale WSL_INTEROP unset when no live socket exists" "$tmp/emptyrun" "<unset>" "WSL_INTEROP=$tmp/wslrun/999_interop"
else
  echo "skip: python3 not on PATH, case 31 (WSL_INTEROP resolution) not run" >&2
fi

# 32. Unexecutable / missing explicit browser fails closed with exit 3 ("not shown"),
#     never printing "launched:".
rm -f "$mark"
WSL_DISTRO_NAME=Fake DELIVERABLE_BROWSER="$tmp/does-not-exist-browser" "$BIN" "$tmp/page.html" >"$tmp/out" 2>"$tmp/err"; rc=$?
[ "$rc" -eq 3 ] && grep -Fq 'not shown: could not launch does-not-exist-browser' "$tmp/err" && [ "$(cat "$tmp/out")" = "$tmp/page.html" ] && ! grep -Fq 'launched:' "$tmp/out" "$tmp/err" && ok || bad "missing explicit browser: rc=$rc out=$(cat "$tmp/out") err=$(cat "$tmp/err")"

if [ "$fail" -eq 0 ]; then
  echo "ok — open-deliverable: $pass passed, $fail failed"
else
  echo "FAIL — open-deliverable: $pass passed, $fail failed" >&2
  exit 1
fi
