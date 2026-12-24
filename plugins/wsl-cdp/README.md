# wsl-cdp

[![CI](https://github.com/StartupBros-com/hov-stack/actions/workflows/plugins-ci.yml/badge.svg)](https://github.com/StartupBros-com/hov-stack/actions/workflows/plugins-ci.yml)
[![Latest release](https://img.shields.io/github/v/release/StartupBros-com/hov-stack?filter=wsl-cdp--v*&label=release)](https://github.com/StartupBros-com/hov-stack/releases?q=wsl-cdp&expanded=true)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

Let AI agents (Claude Code, Codex, cron jobs, plain scripts) running **inside WSL2** drive your **real, logged-in Windows browser** (Chrome, Edge, or Brave) over the Chrome DevTools Protocol.

The agent browser is a **dedicated, hardened profile**: you choose the browser explicitly at setup, the profile stays bound to that vendor, and it keeps sessions — never passwords (the save-password bubble and browser sign-in are disabled per-profile; anything saved anyway is scrubbed at the next launch). Version history: [CHANGELOG](CHANGELOG.md).

```
WSL 127.0.0.1:9223 ──(local relay)──► WIN_IP:9224 ──(netsh portproxy)──► 127.0.0.1:9223 browser
                                                                          (dedicated agent profile)
```

```bash
wsl-cdp setup-windows   # once, elevated (UAC): portproxy + scoped firewall rule
wsl-cdp up              # launches the browser (agent profile) + the relay, verifies end-to-end
wsl-cdp read https://github.com/notifications   # the page's text, from a tab that closes itself
wsl-cdp open https://github.com/notifications   # or a tab to keep working in; prints its id
wsl-cdp text TAB        # read the page as the agent sees it
wsl-cdp screenshot FILE TAB   # PNG through the agent's eyes
```

Log the agent profile into a site once; sessions persist across restarts and reboots, until the site itself ends them. That includes sites whose login cookie has no expiry date, which a browser normally forgets when it closes: `up` launches with switches that keep those, and reopen the last tabs. A browser you start some other way on this profile, without them, forgets those logins.

> [!WARNING]
> **A CDP debug port is full control of that browser profile.** Any process that can reach `127.0.0.1:9223` (and any process on Windows that can reach the browser's loopback port) can read and act as every account that profile is logged into. wsl-cdp mitigates by design: the browser only ever listens on loopback, the portproxy is closed to the LAN by a firewall rule scoped to the WSL NAT range, and everything runs in a **dedicated profile**. The mitigation that matters most is still yours: **log the agent profile into only what agents should touch. Never your primary profile, never banking, never anything with irreversible sends.** If you point agents at pages you don't control, treat page content as untrusted input (prompt injection against an authenticated session is the live threat model).
>
> **On a multi-distro machine, "loopback" is shared.** Every WSL2 distro shares one network namespace ([microsoft/WSL#4304](https://github.com/microsoft/WSL/issues/4304), by design), so a process in a *different* distro can reach `127.0.0.1:9223` too — the relay is byte-blind and does not authenticate. The Windows firewall does not isolate co-resident distros, and its NAT-range scope (`172.16.0.0/12`) also admits Docker networks and other hosts in that range. If you run untrusted code in another distro or a container, that is the boundary to think about. `wsl-cdp doctor` warns when it sees other distros installed.

## Why this exists

Extension-based integrations (e.g. Claude in Chrome) pair the browser with the CLI over a **native messaging host**: the browser spawns the CLI as a child process. A Windows browser cannot spawn a process inside the WSL2 VM, so that architecture is structurally dead for WSL users. Claude Code additionally hard-gates it (*"Chrome integration isn't supported in WSL"*; see [anthropics/claude-code#41625](https://github.com/anthropics/claude-code/issues/41625), closed not-planned, and [#23907](https://github.com/anthropics/claude-code/issues/23907)). The pain is well documented: an [open chrome-devtools-mcp issue](https://github.com/ChromeDevTools/chrome-devtools-mcp/issues/405) for WSL2, multiple recipe blog posts, unanswered HN questions.

The working practitioner path is raw CDP into a dedicated, persistently-logged-in profile. wsl-cdp packages that path so it stops being folklore.

## What's actually hard (and handled)

Each of these is a silent failure if you wire the bridge by hand:

- **Chromium 136+ ignores `--remote-debugging-port` on the default profile.** The flag only works with a dedicated `--user-data-dir` ([announcement](https://developer.chrome.com/blog/remote-debugging-port)). Conveniently, the dedicated profile is also the security boundary you want.
- **`--remote-debugging-address` is gone.** The DevTools server binds loopback only, so WSL2 (NAT mode) cannot reach it without a Windows-side `netsh portproxy`.
- **DevTools echoes the request Host into `webSocketDebuggerUrl`.** Clients get `ws://127.0.0.1:9223/...`, which only resolves from WSL through a *same-port* local relay. This is why `wsl-cdp-forward.py` exists (byte-blind, so WebSocket upgrades and multi-MB screenshot frames pass through).
- **Stale portproxy rules self-loop.** A leftover rule on the browser's own port grabs `127.0.0.1:9223` first, pushing the browser to `[::1]` and looping IPv4 traffic into empty replies. `setup-windows` sweeps both ports before adding its one rule (idempotent: run twice, get one rule).
- **The WSL gateway IP changes across reboots.** `up` re-resolves it and restarts a stale relay automatically.
- **`--remote-allow-origins` is required** for cross-host WebSocket handshakes, a separate failure mode that looks like a network problem.
- **WSL interop is flaky — and sometimes it wedges entirely.** `netsh.exe` can transiently return empty output with exit 0 (wsl-cdp retries instead of misreading it as "rule missing"), but the vsock channel can also *hang* every Windows-exe call (`UtilAcceptVsock: accept4 failed 110`). Every interop call therefore runs under a timeout (`WSL_CDP_WIN_EXEC_TIMEOUT`, default 8 s), `doctor` has an explicit interop row and refuses to report "no portproxy rule" on the strength of a dead netsh, and `up`/`setup-windows` hand you the Windows-side recovery instead of misdiagnosing a firewall: run the staged `%USERPROFILE%\.wsl-cdp\wsl-cdp-setup.ps1` elevated, paste `wsl-cdp print-launch --windows` into a normal PowerShell, then `wsl-cdp up` adopts the running browser — the relay itself never touches interop. (9p file access under `/mnt/c` is a separate channel and keeps working; `wsl.exe --shutdown` from Windows is the durable fix.)
- **Brave's updater fights a second instance of a shared install.** Brave's `Application\brave.exe` is a version stub; a background scheduled task (`BraveSoftwareUpdateTaskMachineUA`) stages updates into a new versioned directory that can only swap in once **no** `brave.exe` is running. Launch an agent instance while your daily Brave is open and the pending update relaunch-loops the new window — `--user-data-dir` isolates the profile, not the install. wsl-cdp therefore autodetects Chrome/Edge before Brave (a different install can't contend with your daily browser) and passes updater-suppression flags. If you pin Brave via `WSL_CDP_BROWSER` and hit the loop: close **every** Brave window, launch Brave once so the update completes, then `wsl-cdp up`.
- **A CDP-exposed profile must not accumulate credentials — reflexes die hard.** Users click "Save" on the password bubble, and a saved password in this profile is readable by anything that can reach the debug port. wsl-cdp enforces hygiene instead of advising it: every `up` launch seeds the agent profile's `Preferences` so the save-password bubble and browser sign-in never render (per-profile — your daily browser is untouched; Windows policy registry keys would be machine-wide, which is why they're not used), launches with `--disable-sync`, and scrubs any saved passwords that slipped in (`Login Data` stores are separate from `Cookies`, so sessions survive). `wsl-cdp harden` applies the same on demand; `doctor` reports a `profile-hygiene` row. Hygiene applies when `up` actually **launches** the browser — `down` leaves the window open by design, so to harden an already-open profile close the agent window first (then `up` or `harden`); `up` and `doctor` warn whenever saved passwords are pending.
- **Chromium profiles are not portable across vendors**, and the agent profile dir is browser-independent — so `up` records which browser first launched the profile (`%USERPROFILE%\.wsl-cdp\browser`) and keeps using it even if the autodetect order changes in a later release. Your logged-in sessions stay with the browser that created them. To switch vendors deliberately, set `WSL_CDP_BROWSER` (or delete that file) — and expect to log in again. Upgrading from ≤ v0.3.0, where Brave ranked first and nothing was recorded: your first v0.3.1 `up` autodetects fresh, so if you had a logged-in Brave agent profile, pin Brave with `WSL_CDP_BROWSER` before running `up`.

`wsl-cdp doctor` checks every link independently and names the first broken one with its exact remediation. A live relay is never allowed to mask a dead Windows side.

## Install

```bash
curl -fsSL "https://raw.githubusercontent.com/StartupBros-com/hov-stack/main/plugins/wsl-cdp/install.sh?$(date +%s)" | bash
```

Or clone and symlink `wsl-cdp` onto your PATH; the scripts resolve their siblings via their own location. Claude Code users can instead install the plugin (skill + guided `/wsl-cdp:setup`) from the House of Vibe marketplace:

```
/plugin marketplace add StartupBros-com/hov-stack
/plugin install wsl-cdp@hov
```

Requirements: WSL2 (NAT networking), `jq`, `python3` (stdlib only), node ≥ 22 for the `eval`/`text`/`screenshot` verbs (built-in WebSocket; no npm installs).

## Commands

| Command | What it does |
|---|---|
| `up` / `down` | bring the chain up (self-healing) / stop the relay |
| `status [--json]` / `doctor [--json]` | per-link health, exit code = first broken link, remediation attached; `--json` emits `{ok, exit, checks:[…]}` for scripts |
| `read URL [--shot FILE]` | load a page in a background tab of its own, wait for it to settle, print its text (and save a screenshot), close the tab (needs node ≥ 22) |
| `open [--new] URL` | open a tab and print `<id>\t<url>`; a session that already has the address open and has only read it gets that tab back, reloaded |
| `close ID...` | close tabs; a word that is not a tab id is skipped and named, and the exit code is then 2 |
| `tabs [--json]` | every page tab in the browser |
| `tabs --mine` / `tabs --long` | this session's tabs / every tab with its owner, state, age and last use (needs node ≥ 22) |
| `hold ID...` | never close these tabs automatically |
| `release ID... [--after SECONDS]` | what these tabs hold is saved: close each once it has sat unused that long (default 3 hours), even a held one; an `eval`, `upload`, `click`, `type`, `key` or `hold` in it first cancels this |
| `gc [--dry-run]` | close the tabs the rules below allow, now, and print each one; `--dry-run` only lists them |
| `version` | the installed version |
| `eval JS [TAB]` / `text [TAB]` / `screenshot [FILE] [TAB]` | page access over the WebSocket layer (needs node ≥ 22); with no TAB, these and `upload` use the newest tab your session opened and fail when it has none open; a shell with no session owns no tab, so it must name the TAB (with none, a usage error and nothing reaches the browser) |
| `click SELECTOR TAB` | a real left click (`Input.dispatchMouseEvent`, so the page gets trusted events, as from a person) in the middle of the element's box, after scrolling it into view; refused, with nothing sent, when nothing matches, the element has no box on screen, or something else covers that point; prints what it hit. TAB is required |
| `type [--replace] SELECTOR TEXT TAB` | click the field, then `Input.insertText`: TEXT goes after what the field holds, or replaces it with `--replace` (`--replace SELECTOR ''` empties it); refused before the click when the target takes no text (a checkbox, a button, a read-only field), and refused when the click does not put focus on the field; fails when the page drops the text and warns when it cuts or changes it; prints the field's new length, never its value. Top page only (no iframe or shadow root). TAB is required |
| `key KEY TAB` | one real key press in the tab: Enter, Tab, Escape, Backspace, Delete, Space, the arrows, Home, End, PageUp, PageDown, each optionally after `Shift+`, `Control+`, `Alt+` or `Meta+`. TAB is required |
| `login [--retry] TAB` | sign in to the site a tab is on, with a login a person saved for agents. Off until you set it up: [Saved logins](#saved-logins-off-unless-you-set-them-up) |
| `upload FILE SELECTOR [TAB]` | set FILE on a page's file input (`DOM.setFileInputFiles` + the `input`/`change` events its JS listens for) — drives upload UIs that have no API, e.g. a GitHub repo's social-preview image; `/mnt/<drive>` files pass straight through, Linux-side files are staged to the Windows side and cleared at the next launch or `harden` (doctor warns while any linger) |
| `browsers [--json]` | installed browsers in autodetect rank order, flagged `recommended` / `running` / `recorded`; `--json` adds which one `up` would use (`selected` + `source`) — the input for an explicit browser choice at setup time |
| `harden` | scrub saved passwords from the agent profile and disable the password-save / browser-sign-in UI per-profile (sessions untouched); auto-runs at every `up` launch — the verb exists for on-demand use with the browser closed |
| `print-launch [--windows]` | show the exact browser command line (port + profile are emitted as a unit); `--windows` emits it PowerShell-paste-ready for launching from the Windows side |
| `setup-windows` | the one elevated step, once; idempotent |
| `mcp-add` | write a per-repo `.mcp.json` entry for `chrome-devtools-mcp --browserUrl=http://127.0.0.1:9223`. Its page ids are numbered afresh each time its server starts, so after a resumed session an old `pageId` can name a different tab with no error: open a new page instead. wsl-cdp's own tab ids are the browser's and stay put |

`tabs` and `open` print tab-separated rows: `<id>\t<url>` (one page target per line) — pipe to `cut -f1` for ids, `cut -f2` for urls. `tabs --json` gives `[{id, url}, …]` instead. `browsers` prints `<rank>\t<name>\t<path>\t<flags>` (flags comma-joined, `-` when none); its `--json` shape is `{browsers: [{rank, name, path, running, recorded, recommended}], selected, source}` with `running` null when Windows interop is down (unknown, never assumed false).

### Tabs: who opened what, and what closes

Every agent session on the machine drives the same browser, so a tab nobody closes stays open for good. From 0.4.0 `open` and `read` write a small record for each tab they make: which session opened it, on what address, when it was last used, and whether it was only read (`text`, `screenshot`) or driven (`eval`, `upload`, `click`, `type`, `key`). The records live in `~/.local/state/wsl-cdp/tabs/<port>/`. The session is the one Claude Code names in `CLAUDE_CODE_SESSION_ID`; a script can name its own with `WSL_CDP_OWNER`, and with `WSL_CDP_OWNER_PID` set to its process id its tabs count as in use while that process runs (without it, the 6-hour rule for an ended session below applies once it stops calling). A caller with neither gets the old behaviour: a new tab every time, no record. The one exception is `read`, which records its own short-lived tab for every caller, so that a tab left by a killed `read` is still closed.

- **Reuse.** `open URL` hands a session back its own tab when it already has that address open, has only ever read it, the page is still on that address and nothing used it in the last minute. The tab is reloaded and brought to the front, as a new one would be, and `open` returns once the reload is under way: like a new tab, the page may still be loading. A tab whose reload has not started within 4 seconds is left alone and a new one is opened. A tab that was driven is never reloaded, and neither is a held one. `open --new`, or `WSL_CDP_TAB_REUSE=0`, always opens a tab.
- **Closing.** After an `open` or a `read`, and from 0.7.0 after `text`, `eval`, `screenshot`, `upload` and `tabs --long` (from 0.8.0 also `click`, `type` and `key`) once a record exists, at most once a minute, a detached pass closes recorded tabs that are safe to close: one that was only read, or that its session replaced with a newer tab on the same address, once it has gone unused for 30 minutes and is still on the address it was opened on; one left on a sign-in page, unused for 10 minutes (`WSL_CDP_TAB_IDLE_SIGNIN`); one whose session has ended, unused for 6 hours; any unused for a day; and a `read` tab left behind by a killed call, after 5 minutes. A sign-in page is ChatGPT's `https://chatgpt.com/auth/*`; `WSL_CDP_TAB_SIGNIN` adds patterns, comma-separated, `*` as the wildcard. A tab on a sign-in page, whatever the rule that closes it, is looked at again just before it closes and kept if it has moved on. `wsl-cdp gc` runs the same pass on demand and `gc --dry-run` lists what it would close, and changes nothing: it moves no record and deletes no saved text or note.
- **Never closed automatically:** a tab with no record (anything a person opened, and every tab that predates 0.4.0); a held tab nobody has released, unless `WSL_CDP_TAB_SAVE_IDLE` is set (below); a tab showing in a browser window; the browser's last tab. `read` follows the last of these too: when its tab is the only one the browser has, it leaves the tab open and says so, because closing it would close the browser.
- **One call at a time on a tab.** While a reuse is reloading a tab or the pass is closing one, an `eval`, `text` or `screenshot` on that tab waits for it, up to 10 seconds, and then acts on what is there. The pass and the reuse look at a tab's record again after taking it, so a tab that was driven a moment ago is neither reloaded nor closed.
- **A browser that stops answering.** Every request to the browser has a time limit (10 seconds, less for the steps `open` can do without). When the browser does not give `open` a tab in that time, `open` fails and does not ask again, since a slow browser may still make the first one.
- **Held tabs.** `wsl-cdp hold ID` marks a tab as never to be reloaded, and never to be closed until it is released. ChatGPT temporary chats (`*temporary-chat=true*`) are held from the moment they open, because the chat is lost when its tab closes; `WSL_CDP_TAB_HOLD` adds more address patterns, comma-separated, `*` as the wildcard. A pattern holds a tab while the page it shows, or the address it was opened on, matches, except while the page is a sign-in page: a temporary chat sent to sign in never loaded, so it is closed as above. Once wsl-cdp has seen a tab on a temporary chat's conversation (`https://chatgpt.com/c/...`), or on a `WSL_CDP_TAB_HOLD` pattern, it stays held wherever the page goes next, as a `hold` does. Seen means any call in the tab, the address an `eval` or `upload` leaves it on, a `tabs` listing, or the closing pass. Held tabs are the one class that still grows without limit, unless whoever opens them closes or releases them, or the machine sets `WSL_CDP_TAB_SAVE_IDLE`.
- **Released tabs.** `wsl-cdp release ID` says what a tab holds is saved elsewhere, so it may close once nobody has used it for a while: 3 hours by default, `--after SECONDS` per call, `WSL_CDP_TAB_IDLE_RELEASED` for the default. The window runs from the release, or from the last use after it. A session keeps only its 2 newest released held tabs, by last use, open for follow-ups (`WSL_CDP_TAB_KEEP_RELEASED`): its older released held tabs close once unused for a minute, whatever window they were given. A released page that is not held does not count; it closes under the other rules. It is the only way a held tab is closed automatically, apart from the idle save below. Reading the tab (`text`, `screenshot`) restarts the clock. Driving it (`eval`, `upload`), as a follow-up question does, takes the release back, because the page then holds something nothing saved; so does `hold`. A drive that begins while `release` is running makes it withdraw itself (`withdrawn` in its output), so the tab stays held. The guards above still apply: a released tab showing in a window, or the browser's last tab, stays. A script that has saved a temporary chat's reply calls `release` rather than `close` when it may still send a follow-up.
- **Idle held tabs, saved and closed (off unless set).** With `WSL_CDP_TAB_SAVE_IDLE=SECONDS`, a held tab nobody has released or used through the CLI for that long has its text saved, then closes. The pass reads the page's text twice, 3 seconds apart, and saves it only if both reads agree and are not empty; a page still being written is kept. The text goes to `~/.local/state/wsl-cdp/tabs/<port>/saved/<id>.txt` (readable by you only, with the address, title, owner and times at the top), and the page's HTML beside it when under 20 MB. The record is looked at again after the save, and the tab is kept if anything used it meanwhile. A tab showing in a window, and the browser's last tab, stay. Saved files are deleted after 30 days. The rule keys on time unused alone, whether or not the session is still running, so set it longer than any wait your tools leave a held tab untouched: a script that sends into a chat and comes back for the reply hours later needs a longer setting, or a `text` in the tab now and then.
- **Tabs the browser discards.** To save memory, Chrome discards hidden tabs, and a discarded tab comes back under a new id with the same address and title. From 0.7.0 the pass follows the record to the new id. It keeps a note of every page it saw (`look.json`), and a recorded tab that is gone moves to the one page that is new since that look, shows the address the tab last showed, and does not answer: a discarded tab accepts a connection and then answers nothing until a person shows it again, while a loaded page answers within milliseconds. Each move is a `relinked` line in `tabs.log`, and the old id's error names the new one. A tab discarded and not used since holds nothing until a person shows it, so the idle save writes only its address and title before closing it, and `open` does not reuse it; once a followed tab has been used again, its silence no longer counts as a discard, and the idle save keeps it rather than close it unread. A move needs the missing tab to be the only page from that look now gone from its address, whether or not that page had a record: when two pages there are gone at once (two of your tabs, or yours and one a person opened), or two silent pages show it, nothing moves and the record is dropped as before. A page the pass could not ask keeps its record until the next pass asks again.
- **Finding out.** Each automatic close, reuse and relink is one line in `~/.local/state/wsl-cdp/tabs.log`. A command given the id of a tab the pass closed says so, with the reason, where its text was saved if it was, and the address to open again. `tabs --long` and `gc` say on stderr what the tabs with no record are and point at `chrome://discards`, which shows which tabs the browser discarded.
- **Is the session still running?** A session's tabs close 6 hours after its process is gone. From 0.7.0 a session whose process changed, as on a resume, still counts as running while Claude Code's registry (`~/.claude/sessions/<pid>.json`, or `WSL_CDP_SESSIONS_DIR`) names it under a running process.

Tabs restored by a browser restart come back under new ids. One that loads has no record and is never closed automatically. One the browser leaves unloaded until a person shows it looks like a discarded tab, so it can keep the record it had before the restart (see above) and then closes under the usual rules; a tab a person opened never had one.

### Saved logins (off unless you set them up)

`wsl-cdp login TAB` signs an agent in to a site whose session has ended, instead of waiting for you. It does nothing until `WSL_CDP_LOGIN_CMD` names a program you provide, usually a few lines around your password manager. wsl-cdp stores no password itself.

- **What your program does.** It is run as `PROGRAM get HOST`. It prints `{"username": "...", "password": "...", "totp": "123456"}` (`totp`, the current code, is optional), or exits `3` when nothing is saved for that host. `HOST` is what the browser says the tab's top page is, with the port when it is not 443. Which logins agents may use, and on which hosts, is decided there: compare the whole host, and keep email, banking and anything that can open your other accounts out of it. What it writes to standard error is thrown away, in case it holds part of a login.
- **What gets filled in.** Only a form that says it is a sign-in form, by its button, its heading or its address, on an https page. The user name, the password and a code go in, on one page or several, "remember me" is ticked, and the form's own button is pressed. When a site offers a code or an app first, `login` presses its "Use your password"; when it asks "Stay signed in?", `login` answers Yes. A form that says it makes an account, changes a password or asks for a card is left alone, and so is one on a page you are signed in to already, inside a frame, or behind a CAPTCHA. `login` goes by the words on the page, in English, so a page that describes itself badly can still fool it. What holds whatever the page says: a login is typed only on a host your program gives it for.
- **How it ends.** Exit `0` means the page now shows a way to sign out, or has one in a closed menu after `login` answered Yes to "Stay signed in?" or was let in without a password, and that the page says nothing about a wrong password or an approval still to give. When the form is gone but nothing shows that it worked, `login` says so and exits `1`: read the page. Whenever a person is needed, it says what for and leaves the tab open.
- **It does not lock accounts by trying.** Only one session at a time signs in to a host. Each password sent is written down first, in `~/.local/state/wsl-cdp/logins.log` (time, host, outcome, session; never the login). After `login` sees a host refuse a login, it does not send it there again until `login --retry`. After one that it did not see work or fail, it waits 12 hours, unless the site got as far as "Stay signed in?".
- **What it does not protect.** The password is not in anything `login` prints, but this is not a wall: an agent with a shell can run your program too. Save only logins you would let an agent hold.

**Exit codes:** `0` ok · `1` chain/forwarder down (or a CDP call failed after the chain proved healthy) · `2` usage error / invalid argument / unknown flag · `3` end-to-end check failed. Unknown flags and stray arguments are rejected loudly rather than ignored, so a wrong guess never returns a false success.

Environment: `WSL_CDP_PORT` (9223) · `WSL_CDP_PROXY_PORT` (9224) · `WSL_CDP_WINUSER` (autodetected) · `WSL_CDP_BROWSER` (autodetected: Chrome → Edge → Brave, Brave last because of the updater contention above; once a profile has been launched, its recorded browser outranks autodetection) · `WSL_CDP_USERS_ROOT` (`/mnt/c/Users`; override the Windows users root, mainly for tests) · `WSL_CDP_WIN_EXEC_TIMEOUT` (`8`; seconds each Windows-exe interop call may take before it is treated as wedged) · `WSL_CDP_OWNER` (the session a tab is recorded under; defaults to `CLAUDE_CODE_SESSION_ID`) · `WSL_CDP_STATE` (`~/.local/state/wsl-cdp`) · `WSL_CDP_LOGIN_CMD` (unset; the program `login` asks for a saved login) · `WSL_CDP_TAB_REUSE` / `WSL_CDP_TAB_SWEEP` (`0` switches reuse / the automatic pass off) · `WSL_CDP_TAB_HOLD` (extra address patterns to hold) · `WSL_CDP_TAB_REUSE_FLOOR` (`60`) · `WSL_CDP_TAB_IDLE_READ` (`1800`) · `WSL_CDP_TAB_OWNER_GRACE` (`21600`) · `WSL_CDP_TAB_IDLE_MAX` (`86400`) · `WSL_CDP_TAB_IDLE_RELEASED` (`10800`, the `release` window when no `--after` is given) · `WSL_CDP_TAB_SAVE_IDLE` (`0`, off; seconds a held tab may sit unused before its text is saved and it closes), all in seconds.

## How it compares

Several tools touch this space. None has this shape — and none of them manages the agent profile at all, let alone enforces its hygiene (dedicated vendor-bound profile, no saved passwords, no browser sign-in, automatic scrub):

| Tool | What it is | vs wsl-cdp |
|---|---|---|
| [chrome-devtools-mcp](https://github.com/ChromeDevTools/chrome-devtools-mcp) | Google's official MCP server; generic `--browserUrl` attach | The best *driver* once a bridge exists, but it does not build the WSL2 bridge. Use both: `wsl-cdp mcp-add` wires it to this bridge. |
| [chrome-cdp-skill](https://github.com/pasky/chrome-cdp-skill) | Popular CDP verb CLI | Same-host only; no WSL awareness at all. If your agent and browser share an OS, use that. |
| [browser-ipc-cdp](https://github.com/alexis14kl/browser-ipc-cdp) | MCP server that automates the WSL portproxy/firewall | Real engineering (its dynamic-port design is clever; credit where due), but MCP-only distribution, no operator CLI, no doctor. |
| Claude in Chrome extension | Native-messaging pairing with **your real profile** | Structurally unavailable from WSL2; Chrome/Claude-only even where it works — and it rides your primary profile, where wsl-cdp insists on a separate, hardened one. |
| Recipe blogs / setup-script repos | The same chain, hand-rolled | Where this knowledge lived before; no health model, no idempotency, no stale-rule handling. |

## Limitations (read before relying on it)

- **NAT networking assumed** (the WSL2 default). Under `networkingMode=mirrored` you may not need the portproxy at all, but mirrored-mode loopback has [documented reliability issues](https://github.com/microsoft/WSL/issues/40343), which is why this bridge doesn't build on it.
- **Attended use is the sweet spot.** For sustained unattended automation, a Linux-side headless browser (Playwright in WSL) is more robust than any cross-VM bridge. Use this tool for what only a real logged-in browser can do.
- **CAPTCHAs, passkeys and first logins are yours.** Sessions persist after you log in once. `login` can sign back in with a login you saved for agents, if you set that up; nothing here tries to get past a check that asks for a person.
- **Chromium vendors periodically harden CDP** (the 136 profile change broke this tool class industry-wide). Expect occasional breakage; `doctor` is built to localize it.

## Releases and HoVStack

This plugin lives at `plugins/wsl-cdp/` in [StartupBros-com/hov-stack](https://github.com/StartupBros-com/hov-stack). Releases follow the [plugin release recipe](https://github.com/StartupBros-com/hov-stack/blob/main/docs/release/plugin-release-recipe.md):
a `VERSION` bump merged to hov-stack `main` tags `wsl-cdp--v<version>`, and the release workflow drafts the release once the plugin's CI passes.
The marketplace entry is then repinned and the release published, and the release train announces it.

## License

MIT. Extracted from a personal agent harness where every design constant above was learned the verified-failure way.
