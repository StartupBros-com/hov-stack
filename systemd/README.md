# Systemd units

These are the systemd user and system units from the author's machines, trimmed to the ones that make sense without the rest of that setup. Each `.service` points at a script in `scripts/`, which `./setup` links into `~/.claude/scripts/`. Units refer to those scripts as `%h/.claude/scripts/...`.

## What ships

Plain `./setup` refreshes installed user units without changing timer activation. `./setup --enable-units` installs user units and reconciles timers; `./setup --root` reconciles the managed lock, Docker policy and workstation system units. Both flags require a host row in `hosts.tsv`, normally in the overlay. This public tree carries no roster. Without a declared role, review and copy the units below by hand.

Every timer file lists its own schedule. Read the timer before enabling it; the tables below are a summary.

## Units from the overlay

A host can install units of its own that this repository does not ship, such as a private repository's timers. List them in the overlay's `units` file, one per line, with a tab character where `<TAB>` is shown:

```
example-backup.service<TAB>systemd/example-backup.service
example-report.timer<TAB>systemd/example-report.timer<TAB>on
```

- The first field is the name to install under `~/.config/systemd/user/`: a unit file, or a drop-in written as `<unit>.d/<file>.conf` (`example@.service.d/override.conf` is one). Names use letters, digits, `@`, `.`, `_` and `-`, and `..` is refused.
- The second field is the source, a regular file. A relative path is read from the overlay directory with symlinks resolved; an absolute path is used as written.
- The optional third field, `on`, is for timers: `./setup --enable-units` enables and starts each `on` timer. A timer without it keeps its current state. A template timer (`example@.timer`) cannot take `on`, since it has no instance to start.
- Blank lines, `#` comment lines and CRLF line endings are accepted.
- A bad row is reported with its line number and skipped, and the other rows still apply. These are bad: a missing field, a name that breaks the rules above, a missing source, a name listed twice, a name this repository already ships, a name another installer owns, and `on` on anything but a plain timer. The names other installers own are the units `lib/manifest.sh` links into the unit directory (each is a symlink to a file in this repository) and the `50-hygiene-posture.conf` drop-ins that the hygiene posture writes. A drop-in for one of this repository's units is allowed, and so is any other drop-in for a hygiene unit.
- `./setup --enable-units` does not write a name that resolves outside `~/.config/systemd/user/`, such as a symlink to another file or a drop-in directory linked elsewhere. It reports the name and fails, the way the refresh already refuses one.

Plain `./setup` refreshes the installed copies the way it refreshes this repository's units, with the same backup and pending-reload record; it installs no new ones. `./setup --check` and `sync.sh check` report a missing or differing copy, each refused row, and an `on` timer that is not enabled. `sync.sh push` never copies these units into this repository. Each listed unit file (drop-ins aside) also counts as foreign, so `sync.sh check` and `unit-health` do not report it as unowned and it need not be repeated in `foreign-units`. A template, listed as `example@.service` here or as `example@` in `foreign-units`, also covers its instances, such as `example@daily.service`.

### Deleting a row

Deleting a row removes its unit at the next `./setup --enable-units`, the same run that installs a new row.

- **The install record.** Each copy `--enable-units` installs is noted in `~/.claude/.hov-stack/overlay-units-installed`: its name, the sha256 of its bytes, and the units file that listed it. Plain `./setup` adds a copy that already matches its source, so units installed before the record existed are covered too.
- **What gets removed.** A recorded copy that its units file no longer lists is removed when all of these hold:
  - the units file was read with no refused rows, and still lists at least one unit (one that lists none reads the same as a file an editor or a checkout left empty);
  - the copy's bytes are still the recorded ones, and it resolves inside `~/.config/systemd/user/`;
  - a systemd user manager answers;
  - it is not a template, and it is disabled or static and inactive;
  - no loaded unit triggers it while enabled or active, or names it in `Wants=`, `Requires=`, `OnFailure=` and the like;
  - no unit file still in the unit directory names it in such a line, in a socket's `Service=`, in `Sockets=` or in `Slice=`, and no timer, socket or path of the same name is installed to trigger it. A value continued onto the next line after a backslash counts, as systemd reads it. systemd tracks those links for loaded units only, and a disabled timer is not loaded.

  A drop-in skips the state checks, since removing one is the same change a refresh makes when it rewrites one. It still needs the rest. Timers, sockets and paths are removed before services, so a timer and its service delisted together go in one run.
- **Before removal.** The copy goes into `~/.claude/backups/unit-prune-*` first, and the pending-reload record a refresh keeps is written before the first file goes; if it cannot be written, nothing is removed. An emptied drop-in directory goes too, and the user manager is reloaded. A reload that fails, or a run stopped before it, leaves the record, so `./setup --check` reports the reload pending and the next `./setup` makes it.
- **What is left in place.** Any other copy is left installed, with the reason and what clears it: `systemctl --user disable --now -- <unit>` for an enabled unit, `stop` for an active one, `unmask` for a masked one, and so on.
- **Copies from another units file.** A copy another units file recorded, for example under a different `HOV_STACK_OVERLAY`, is never removed. It is reported until it is removed by hand or its row is deleted from the record.
- **When it is dropped from the record instead.** The file stays and nothing is reported when:
  - `UNITS` or the foreign-unit register now claims the name;
  - the copy has become a symlink;
  - the copy is already gone.
- **Everywhere else, it is only reported.** Plain `./setup`, and so the `--sync` run at session start, reports each recorded copy nothing lists any more, as do `./setup --check` (exit 1) and `sync.sh check` (a `DRIFT:` line). None of them removes anything.
- **Not covered.** A unit installed before the record existed and delisted since then has no record, so nothing finds it. Remove such a unit by hand. Two runs writing the record at the same moment can lose a row. That unit is then left installed, as before the record existed. A refresh records it again while its row is still listed.

## Kept units

These need no edits. Copy them as they are.

| Unit | Timer schedule | What it runs | What it needs |
| --- | --- | --- | --- |
| `codex-auto-update` | `OnBootSec=10min`, `OnUnitActiveSec=15min` | `codex-update.sh`: verified Codex CLI update through pnpm | `pnpm` and a network connection to the npm registry |
| `dcg-auto-update` | `OnCalendar=*-*-* 03:30:00` | `dcg-update.sh`: updates the destructive-command guard, and moves the live symlink only if the contract tests pass against the new binary | `dcg` installed; a network connection to GitHub |
| `pkg-cache-prune` | `OnCalendar=Tue *-*-* 01:35:00` | `pkg-cache-prune.sh`: prunes the pnpm, npm and uv caches and stale Hugging Face partial downloads | whichever of those tools you have |
| `session-archive` | `OnCalendar=*:05/10` | `session-archive.py capture`: appends what each agent session transcript gained since the last pass to a compressed, append-only store under `~/.local/share/session-archive`, so a session outlives the agent's own cleanup. A pass walks the transcript folders in full once their last full walk is 50 minutes old, and in between looks only at recent files and changed folders | the `zstd` command; turned on by hand, see below |
| `session-search` | `OnCalendar=*:07/10` | `session-search.py index`: reads what each archived transcript gained since the last run and adds it to a full-text index under `~/.local/share/session-search-tantivy` where `hov-search` is installed, else `~/.local/share/session-search-fmt3`; `session-search.py search` reads either, `hov-search` only the first | the `session-archive` store and the `zstd` command; turned on by hand, see below |
| `skills-update` | `OnCalendar=Sun *-*-* 04:30:00` | `update-skills.sh`: weekly global skills update | a network connection to the npm registry |
| `telemetry-archive` | `OnCalendar=*-*-* 06:40:00` | `telemetry-archive.py capture`: keeps the usage records other tools delete (each finished day of hov-router requests, GitHub visitor counts, which session opened which pull request) under `~/.local/share/telemetry-archive` | the `zstd` command, a hov-router database and a `gh` login; turned on by hand, see below |
| `work-copies` | `OnCalendar=*:0/10` | `work-copies.py save`: copies uncommitted files and commits on no remote from every worktree into a private store, so an agent can get them back after a wipe or a reset (`work-copies.py --help`) | turned on by hand, see below |
| `wt-sweep` | `OnCalendar=Thu *-*-* 01:15:00` | `wt-sweep.sh`: sweeps git worktrees that have merged or gone stale | shipped plan-only, see below |
| `fstrim.service.d/10-wsl.conf`, `fstrim.timer.d/10-wsl.conf` | the distribution's own `fstrim.timer` | clears the inherited `ConditionVirtualization=` so TRIM runs under WSL2 | a WSL2 host; system scope |

`skills-update` is one of two timers that `./setup --enable-units` admits only through its cron-ownership gate (the other is `mcp-servers-update`, below). Without that installer, enable it by hand like any other.

`work-copies` is installed by `./setup --enable-units` and never enabled by it, because it keeps copies of files that can hold secrets. Turn it on with `systemctl --user enable --now work-copies.timer`. The store is `~/.local/state/work-copies` and copies are kept 7 days; set `WORK_COPIES_DIR` or `WORK_COPIES_KEEP_DAYS` in the overlay's `env` file to change either, and point the store outside the home folder so a stray `rm` there does not reach it. The repositories are the ones `wt-sweep` covers (`REPO_ROOTS`). The first run copies everything and later runs only what changed.

`telemetry-archive` is installed the same way and never enabled by `./setup`, because it keeps records for good and reads GitHub with your login. Turn it on with `systemctl --user enable --now telemetry-archive.timer`. hov-router deletes requests after 35 days and GitHub deletes visitor counts after 14, so a day is lost only when the job has not run for that long. A finished day is saved once and never rewritten; `telemetry-archive.py pr-cost OWNER/REPO#N` prints the sessions behind a pull request and what each used at list price. Prompts and replies are not in it: `session-archive` keeps those.

`session-archive` is installed by `./setup --enable-units` and never enabled by it, because it starts a multi-GB copy of the host's transcripts. Turn it on with `systemctl --user enable --now session-archive.timer`. It follows `~/.claude/projects`, `~/.codex/sessions`, `~/.pi/agent/sessions` and `~/.factory/sessions`. The first run takes several passes (a pass takes no new file after 8 GiB read or 15 minutes), oldest files first; `systemctl --user start session-archive.service` runs the next pass without waiting for the timer, and `session-archive.py capture --full` makes that pass a full walk. `~/.claude/scripts/session-archive.py status` shows the counts and the last pass, `verify` compares stored bytes with the live files, and `cat <transcript path>` prints a stored transcript, including one the agent has since deleted. Those three and `where` only read: they are safe to run while a pass is writing, and `cat` exits 1 when the store holds fewer bytes than were recorded. Every store file is plain zstd, so `zstd -dc <file>` reads it without the script. A pass exits 1, and pages, when a transcript cannot be read, a folder of transcripts cannot be listed, a store file cannot be written or no longer decodes, or the store's disk has under 10 GiB free with files still waiting (`SESSION_ARCHIVE_MIN_FREE_BYTES`). Nothing in the script deletes from the store.

`session-search` is installed the same way and never enabled by `./setup`, because its first runs read the whole archive. Turn it on with `systemctl --user enable --now session-search.timer`, after `session-archive.timer`. It indexes the transcripts (`.jsonl`) of Claude Code, Codex, pi and factory from the archive, never from the agents' own folders, one doc per message, thinking, tool-call or tool-result block. The first build takes several runs (a run takes no new transcript after 8 GiB decoded or 15 minutes); `systemctl --user start session-search.service` runs the next one without waiting. `~/.claude/scripts/session-search.py search "<words>"` prints the best sessions, each with the transcript line that matched (`--json`, `--agent`, `--workspace`, `--days`, `--since`, `--until`, `--limit`, `--group-by file`; `search --help` lists the rest), `show <ref>` prints the transcript around a hit, and `status` shows what is indexed and what is waiting. A search matches blocks that hold every word, and ranks first the blocks where the words stand closest together and in the query's order (`SESSION_RANK=bm25` ranks by word weights alone). Sessions are listed by their best file: the first 120 matching files are ranked again by their transcript cards (a file's title, prompts and replies scored against the query), and each session stands where its best file stands and shows that file's hit. `--session-order baseline` lists sessions by their best block alone, which is also the order while `status` reports the cards unavailable or backfilling. A double-quoted phrase must appear with its words adjacent and in order; uppercase `OR`, `AND` and `NOT`, a leading `-` (`-word`, `-"a phrase"`) and parentheses combine terms, and `*` inside or at the end of a word matches any letters. Lowercase `and`, `or` and `not` are ordinary words; `SESSION_OPS_UPPERCASE_ONLY=0` reads them as operators too. A search run from a Claude Code session leaves out that session's own transcripts (`--keep-own-session` keeps them, `--exclude-session <id>` leaves out others), stops after 120 seconds with the hits found so far (`--timeout`, `0` for none), and, when no session holds every word, searches once more for any of them and says so (`or_retry_of`; `--no-or-retry` turns it off, and a query with `OR` or `NOT` is never rewritten). Those three only read, and are safe while a run or a capture pass is writing. A run exits 1, and pages, when a stored transcript no longer decodes, the index backend fails, the index's disk has under 10 GiB free with transcripts waiting (`SESSION_SEARCH_MIN_FREE_BYTES`), or the run leaves the index holding fewer streams or docs than it found, or cursors over an empty backend folder (`shrank=1`; emptying a stale index and undoing a half-applied batch are allowed to lower the counts). On a host where a heavy read can hurt another service, a drop-in can set `SESSION_SEARCH_BUSY_CHECK` to a command the run asks before its first transcript and every 30 seconds after. Any exit but 0, or a command that cannot start or runs past 20 seconds, leaves the rest for a later run: the summary shows `busy=1`, and the run exits 0 and does not page. The index holds nothing the archive does not: delete its folder and the next runs build it again. A host that installs `hov-search` after its first index keeps the older one until `session-search.py --backend tantivy index` starts the other; from then on every run and search uses that one, a search finds only what has been indexed there until the runs finish, and the old folder can be deleted. An update that changes the index format does the same by itself: the first run after it empties the index and the next runs build it again, and until they finish a search finds only what has been indexed again. Index format 3 lives in its own folder, so the format 2 index in `~/.local/share/session-search` is no longer read or written; it can be deleted once searches on the new folder look right. While the timer is enabled, the next `./setup` (or `/hov-setup`) writes a line into `~/.claude/rules/hov-stack-tools.md` telling agents to search past sessions with this script, and turns cass's line, if cass is installed, into a fallback for periods the archive does not hold; disabling the timer takes both back out on the following run.

Each hit says enough to tell whether it is the conversation wanted. Beside `preview` (the first 200 characters of the matched block, as the index stored them) it carries `title`, the first line of the conversation's opening prompt that says what it is about (a subagent's file takes its main conversation's title, else the task it was handed); `snippet`, up to 240 characters of the matched block around its densest run of the query's words; `kind`, the block's kind; and `words`, `[found, asked]`, how many of the query's words the block holds. `ending`, the opening of the last assistant message in the hit's file, is answered only when `--fields` names it. Title and ending come from the index and are `null` when the opening or the ending says nothing. The excerpt is cut from the archive at query time (`snippet_source: block`), within 750 ms per search and never more than `--timeout` leaves. A hit keeps its preview as its snippet (`snippet_source: preview`, `kind` and `words` `null`) when its block was not read in time (`slow`), the store file no longer holds the indexed bytes or the block no longer starts with its preview (`changed`), its line or block is over the size cap (`large`), or the store file cannot be read (`unreadable`); `--robot-meta` counts each under `_meta.evidence`, and a failed read never fails the search. Everything shown is redacted as a whole text before it is cut. A search that prints no excerpt reads no store file: a `--fields` list without `snippet`, `kind` or `words` (`minimal` and `summary` are such lists), `--robot-format sessions` and `--dry-run`.

Agents search with `hov-search`; the rest of this section is the older `session-search.py search`, for a host without it. When the passage is needed as well as the list, use `session-search.py search "<words>" --first-context 2`. It opens **only the first hit on the returned page**. Choose `0` for the matched line alone, or `1` or `2` for that many physical transcript lines on either side. The passage uses the same redaction and per-block length limit as `show`; ordinary search returns each hit's excerpt, not the lines around it.

With `--json`, `first_passage` contains `ref`, `block` (the matched block within the line), and `text` (the rendered `show` passage). No hits means `first_passage: null`. If the source is missing, no longer matches the index, or lacks the matched block, the command retains the ranked hits, sets `first_passage: null` and `first_passage_error`, and exits nonzero. Use text or a JSON object, not aggregation, dry-run, JSONL, session names only, or `--no-redact` with this option. `--timeout` bounds search, not reading the passage.

Copy and enable a user unit:

```bash
cp systemd/<name>.service systemd/<name>.timer ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now <name>.timer
```

Install the fstrim drop-ins at system scope:

```bash
sudo install -D -m 0644 systemd-system/fstrim.timer.d/10-wsl.conf /etc/systemd/system/fstrim.timer.d/10-wsl.conf
sudo install -D -m 0644 systemd-system/fstrim.service.d/10-wsl.conf /etc/systemd/system/fstrim.service.d/10-wsl.conf
sudo systemctl daemon-reload
```

## The pager

Fourteen of the units, plus the `jsm-auto-update` drop-in `override.conf`, wire `OnFailure=harness-unit-failure-alert@%n.service` (`backup-harness`, `codex-auto-update`, `dcg-auto-update`, `docker-hygiene`, `mcp-servers-update`, `pkg-cache-prune`, `reclaim-sweep`, `session-archive`, `session-search`, `skills-update`, `telemetry-archive`, `tools-auto-update`, `work-copies`, `wt-sweep`). Copy `harness-unit-failure-alert@.service` into `~/.config/systemd/user/` alongside them. It runs `scripts/unit-failure-alert.sh`, which posts through `scripts/discord-notify.sh` and needs `DISCORD_WEBHOOK_URL`, either in the unit's environment or in `~/.secrets`. Without it the alert unit exits 3 and shows as failed. The original job's failure still shows in `systemctl --user list-timers` and the journal either way.

A unit that stays broken pages once per failure streak, not once an hour (#1339). After the 1 h cooldown (`UNIT_ALERT_COOLDOWN`), a failure pages only when the unit finished successfully at least once since its last page, or as a reminder once `UNIT_ALERT_REPEAT` (default 72000 s, 20 h) has passed. A reminder's second line reads `Still failing: N failed run(s) and no successful run since the last alert at ...`. The 20 h default is under a day so a daily job still pages every night it fails. The proof comes from the user manager's journal records (`USER_UNIT=`, catalog ids only); a journal that cannot be read, or does not yet show the failure, pages. `UNIT_ALERT_REPEAT=0` turns the rule off; a unit with `UNIT_ALERT_JOURNAL_LINES=0` keeps the cooldown alone and its journal is never read. The rule makes at most two journal reads, and a read that fails or hangs pages at once, so the alert stays inside its 120 s `TimeoutStartSec`, which also leaves room for a second send 30 s after a failed one. Known limit: a unit whose failure changes cause mid-streak (a different `Result=` or exit status, with no successful run in between) stays quiet until the reminder.

`disk-watermark.service` has no `OnFailure=` on purpose; its comment says why.

## Templates

These carry a `# TEMPLATE:` header at the top that lists the lines to change. "Nothing" means the defaults are generic and the header only says what the unit does.

| Unit | Timer schedule | Lines the header lists | Notes |
| --- | --- | --- | --- |
| `backup-harness` | `OnCalendar=*-*-* 03:30:00` | 17: `Environment=DOTFILES=<clone path>` | Uncomment and point it at a clone of this repository whose origin is private. The script defaults to the checkout it lives in, refuses a public origin, and exits unless the checkout has `sync.sh` at its root, so a checkout of some other private repository fails too. Opt-in: `./setup --enable-units` never enables the timer (it disables it on a satellite). Skip it if something else already backs up `~/.claude/projects` |
| `disk-watermark` | `OnCalendar=*-*-* *:23:00` | 26: `WARN_PCT=90` | Tuned to the author's `/mnt/c` drive; the script's own default is 85. Hourly, but it alerts only on a breach that is new or worse than at its last alert (state in `~/.local/state/hov-stack/disk-watermark/`) |
| `docker-hygiene` | `OnCalendar=*-*-* 01:50:00` | nothing | Ships plan-only |
| `reclaim-sweep` | `OnCalendar=Fri *-*-* 02:05:00` | nothing | Ships plan-only |
| `tools-auto-update` | `OnCalendar=*-*-* 03:45:00` | nothing | The tool set (xf, csctf, ru) lives in `tool-update.sh`, not the unit. The same run upgrades pipx-installed tools through `pipx-update.sh`, then `uv tool` installs through `uv-tool-update.sh`. Both move every package in a tool's environment, not only the tool: the newest release at least 3 days old (`UV_EXCLUDE_NEWER`), a new major of the tool or of a dependency only once 14 days old, never a git, path, url or pinned install (for uv tools also one whose receipt carries constraints or overrides, which the plan cannot see), and never a name listed in the overlay file `pipx-update-skip` (pipx pass) or `uv-tool-update-skip` (uv tool pass), one name per line, `#` comments. After each upgrade the same plan must come back empty, `uv pip check` must pass if it did before, and the tool's metadata and console scripts must be present (a script is run only for a tool listed in the overlay file `tool-smoke`, one `<name> <command and arguments>` per line, whose command must then pass if it passed before); otherwise the environment goes back to its pre-upgrade `uv pip freeze` and the run exits 1 and notifies. A new major held for 14 days also holds the whole tool when the wider floor would lower a dependency uploaded inside that window. No tool starts after 2000 s of the run, and a kill during an upgrade rolls it back first. Rollback restores packages and the manager's record, not the links in the tool bin directory; a tool whose process something keeps running should be listed in the skip file. A third pass, `venv-update.sh`, upgrades everything in the `gsc` and `vastai` venvs except their top-level pins (`venv-install.sh`'s `PINS`, which Renovate moves), under the same floors; its smoke command is `venv-install.sh <name> check` unless `tool-smoke` names the venv, it takes the venv's install lock, and a failed check rolls the venv back the same way. Plan them with `DRY_RUN=1 ~/.claude/scripts/pipx-update.sh` and `DRY_RUN=1 ~/.claude/scripts/uv-tool-update.sh`. Run just the venv pass with `DRY_RUN=0 ~/.claude/scripts/tool-update.sh venvs` (plan: `DRY_RUN=1 ~/.claude/scripts/venv-update.sh`). `./setup --enable-units` enables the timer only where at least one of them, or one pipx or uv tool, is installed, and disables it elsewhere |
| `jsm-auto-update` drop-ins and timer | `OnCalendar=*-*-* 03:00:00` | nothing | Drop-ins for jsm's own `jsm-auto-update.service`; install that first |
| `mcp-servers-update` | `OnCalendar=Sun *-*-* 04:00:00` | nothing | Set `HOV_MCP_EXPECTED_ORIGIN=<owner>/<repo>` in the overlay's `env` file instead: `./setup --enable-units` overwrites the unit, so a value set there would not last. `update-mcp-servers.sh` reads it through `lib/overlay.sh` (an exported `EXPECTED_ORIGIN` wins for one run), refuses any other origin and, unset, exits 2 before touching git. The overlay's `checkout-sync` file lists further live checkouts the same run fast-forwards and syncs (README, "The private overlay") |
| `harness-unit-failure-alert@` | none (started by `OnFailure=`) | 14: `DISCORD_WEBHOOK_URL` requirement | See the pager section |
| `docker-containers.slice` (system) | none | 27, 28: `MemoryHigh=12G`, `MemorySwapMax=6G` | Sized for the author's machine. Needs `"cgroup-parent"` in `/etc/docker/daemon.json` |
| `zram-swap.service` (system) | none | 30, 42, 49: `$HOME/.claude/scripts/zram-swap.sh`; `ZRAM_SIZE=4G` | `%h` would resolve to `/root` in a system unit, so the installed copy needs absolute paths: `./setup --root` renders `$HOME/.claude/` to your harness home; by hand, substitute it |

Install a system template the same way as the fstrim drop-ins, with `sudo install -D -m 0644 <file> /etc/systemd/system/<name>`, then `sudo systemctl daemon-reload`.

The tunnel unit is a user service that has no timer, so enable it with `systemctl --user enable --now pi-local-champion-tunnel.service` after editing it.

## Plan-only defaults

`docker-hygiene`, `reclaim-sweep` and `wt-sweep` can delete things. As shipped they only report what they would do. To turn deletion on, add a drop-in with `systemctl --user edit <unit>`.

`docker-hygiene.service`:

```ini
[Service]
Environment=DRY_RUN=0
Environment=STOP_ORPHANS=1
Environment=REAP_VOLUMES=1
```

`reclaim-sweep.service`:

```ini
[Service]
Environment=RECLAIM_SWEEP_APPLY=1
```

`wt-sweep.service`:

```ini
[Service]
Environment=DRY_RUN=0
```

A drop-in made with `systemctl --user edit` is yours to maintain, and `./setup --enable-units` never touches it. To have `./setup --enable-units` apply a posture for you, and keep it across reinstalls, declare it in the overlay's `hygiene-posture` file (`~/.config/hov-stack/hygiene-posture`, or under `$XDG_CONFIG_HOME` or `$HOV_STACK_OVERLAY`). One setting per line, `<unit-stem> [KEY=value]`; blank lines and `#` comment lines are skipped:

```
wt-sweep DRY_RUN=0
wt-sweep OnCalendar=Thu *-*-* 01:15:00
reclaim-sweep RECLAIM_SWEEP_APPLY=1
pkg-cache-prune
```

- Stems: `wt-sweep` (keys `DRY_RUN`, `PUSH`), `reclaim-sweep` (`RECLAIM_SWEEP_APPLY`), `docker-hygiene` (`DRY_RUN`, `STOP_ORPHANS`, `REAP_VOLUMES`) and `pkg-cache-prune` (`DRY_RUN`). Each also takes `OnCalendar`. Environment values are `0` or `1`.
- A stem on any line is declared, and install enables its `.timer`, a bare stem line included. A timer you did not declare is left as it is; install never disables one.
- Install writes `50-hygiene-posture.conf` under `<stem>.service.d/` (the `Environment=` lines) and `<stem>.timer.d/` (`OnCalendar`), and removes one when its stem or setting leaves the file. Delete that file's lines, not the drop-in.
- The file is checked whole. An unknown stem, an unknown key (`DRYRUN` is an error), a value other than `0` or `1`, a bad `OnCalendar` or a repeated key makes the file invalid: install applies none of it, says so, and exits non-zero after finishing the rest, and `sync.sh check` reports the drift.
- `sync.sh check` also reports a missing or differing drop-in, one no longer declared, and a declared timer that is not enabled.
- An `override.conf` from `systemctl --user edit` sorts after `50-` and still wins.

To keep `reclaim-sweep` away from paths no rule or age floor knows to spare, list them in the overlay's `reclaim-sweep-keep` file, next to `hygiene-posture`. One absolute glob per line; a leading `~/` is your home directory; blank lines and `#` comment lines are skipped. Each `*` matches within one path segment, and it is the only wildcard: every other character, `?` and `[` included, matches itself:

```
# a project's build caches, kept until its next release
/tmp/build-cache-*
~/.local/share/some-index
```

- A pattern keeps the paths it matches, everything under them, and every directory above them, since removing a parent would remove what it holds.
- The list is read on every run, plan or apply, and is checked before any rule or floor. Each run's report has a `keep list:` line, and its "scratch kept" counts name the pattern that kept each entry.
- No file means no list. A file that cannot be read, a broken symlink at the file, at the overlay directory or anywhere above it, a relative `$HOV_STACK_OVERLAY`, a relative pattern or a `.` or `..` segment makes the run refuse to plan or apply: it removes nothing and exits 1.

Run each script once by hand in its default mode first and read what it plans to remove. `STOP_ORPHANS=1` stops Supabase stacks that have no `supabase/config.toml` and no live process; `REAP_VOLUMES=1` removes their database volumes.

## Tests

Each suite runs as `bash tests/<name>.test.sh`. The ones that cover these files:

```bash
bash tests/onfailure-coverage.test.sh
bash tests/unit-path-coverage.test.sh
bash tests/units-declared.test.sh
bash tests/undeclared-units.test.sh
bash tests/systemd-network-online.test.sh
bash tests/unit-failure-alert.test.sh
```

Per-unit suites: `docker-hygiene`, `disk-watermark`, `wt-sweep-alive`, `wt-sweep-reconcile`, `wt-sweep-idle-release`, `pkg-cache-prune-busy`, `pkg-cache-prune-hf`, `jsm-auto-update-wrapper` and `dcg-jsm-prune-guard`, each as `bash tests/<name>.test.sh`. `reclaim-sweep`, `session-archive`, `session-search` and `work-copies` have Python suites (the last two need `zstd`, and fail without it):

```bash
python3 -I tests/test_reclaim_sweep.py
python3 -I tests/test_session_archive.py
python3 -I tests/test_session_search.py
python3 -I tests/test_work_copies.py
```
