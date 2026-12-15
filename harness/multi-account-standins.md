# Account stand-ins for gws, gcloud and aws

On a host with several signed-in Google or AWS accounts, these three CLIs answer as the
default account without saying so. An agent runs the plain command, gets "No messages
found", a 403 or a reauthentication error, and reports that the mail does not exist, the
access is missing or a login is needed. Meanwhile another signed-in account had the
answer. Session search found ten such misses between October and December 2026: seven
with gws, three with gcloud. In each one the operator had to point out the other logins.

`bin/accounts/` holds stand-ins that run the real tool and add what it leaves out. They
name the account that answered and the other accounts signed in on this host, and they
give a command that uses each of those accounts.

## Activation

`claude-env.sh` puts `bin/accounts` first on PATH in a Claude Code Bash tool shell (Bash,
with `CLAUDE_CODE_SESSION_ID` set). Claude Code can cache the old `CLAUDE_ENV_FILE` text
for the life of its process, so a session that was already running picks the stand-ins
up only after a restart.

A session on hov-router's Gemini route runs its commands in agy's shell, which never
reads `claude-env.sh`. agy takes that shell's PATH from the adapter's user unit
(`hov-router-agy-adapter.service`) and puts only its own bin directory in front. So the
unit's `Environment=PATH=` line starts with `%h/.claude/bin/accounts` (hov-router
`docs/antigravity-adapter.md`), and the change takes effect when the adapter restarts.

`HOV_ACCOUNT_STANDINS=off` turns them off. In `claude-env.sh` it keeps the directory off
PATH for the session. In the stand-in it runs the real tool for that one command
(`HOV_ACCOUNT_STANDINS=off gcloud ...`), wherever the directory sits on PATH. The adapter
passes agy only an allowlisted environment, so the switch cannot reach agy's shell from
outside. To remove the stand-ins on that route, drop the entry from the unit's PATH.
Terminals, cron jobs, and Codex or OMP shells keep the real tools.

## The contract

- Stdout and the exit code are the real tool's. Every hint goes to stderr.
- When stderr is the same pipe as stdout (`2>&1 | jq`, `$(... 2>&1)`), a line on a
  successful call with data would land inside the data. So the stand-in skips those lines
  there: the gws account line, the `--account all` summary, the gcloud breadcrumb after
  a non-empty list, and the lines after the identity calls below. Empty-result and failure
  hints still print, because the tool's own output there is not data either. A Claude Code tool shell gives both streams one regular
  file, not a pipe, and agy runs its commands on a terminal, so hints show in both as
  usual. In 75 days of transcripts, 21 of 177
  gcloud calls merged stderr into a parser.
- Options before the command (`aws --region us-east-1 sts ...`, `gcloud --format=json
  projects list`) are read past, so the command is found wherever the options sit.
- When the reader closes stdout (`gws gmail +watch | head -n1`), the stand-in closes its
  end of the tool's pipe too, so the tool stops on its next write as it would alone. A
  hint that meets a reader that has left is dropped, and the exit code stays the tool's.
  Before, the stand-in itself died on that write, and Python's exit code 120 replaced the
  tool's.
- A help call (`--help`, `-h`, a leading `help`; for aws also a trailing `help`) that names
  no account gets one line naming every account and how to pick one, printed before the
  help itself, so `--help 2>&1 | head -40` keeps it. Help text is not data, so this line
  prints even when stderr joins the stdout pipe. A help flag after `--` belongs to the
  command behind it (`gcloud compute ssh vm -- df -h`) and does not count.
- The stand-in runs the real binary untouched (it `exec`s it) when the call already names
  its account, when the host has only one account, for version calls (`--version`, `-V`),
  which scripts parse, and for a call made from inside a stand-in run
  (`HOV_ACCOUNT_STANDIN_ACTIVE`).
- If the hint code breaks before the tool starts, the stand-in runs the real tool as is
  and notes that on stderr. If it breaks after the tool started, it reports the tool's
  exit code and never runs the command a second time.
- Account names are read from the tools' own status and list commands, never from
  credential contents. They are cached in `$XDG_CACHE_HOME/hov-stack/accounts/` (mode
  0600), keyed by the size and mtime of the credential files, so a new login shows up
  on the next call.

## gws

gws keeps one login per config directory, chosen only by
`GOOGLE_WORKSPACE_CLI_CONFIG_DIR`. Upstream 0.7.0 removed its `--account` flag,
`auth list`, `auth default` and `GOOGLE_WORKSPACE_CLI_ACCOUNT`. The stand-in finds the
profiles where gws keeps its default: `~/.config` when `~/.config/gws` exists, whatever
`XDG_CONFIG_HOME` says, else an absolute `XDG_CONFIG_HOME` holding `gws/`. There, `gws` is
`default`, and `gws-NAME` is `NAME`.

`GOOGLE_WORKSPACE_CLI_TOKEN` and `GOOGLE_WORKSPACE_CLI_CREDENTIALS_FILE` outrank the config
dir in gws. A call that names no account and has one of them set runs untouched, as the
caller's pin. A call with `--account` (or `all`) drops both for that call and says so on
stderr, so it runs as the account it names.

| Call | What the stand-in does |
| --- | --- |
| `gws`, `gws --help`, `gws <command> --help` | one stderr line before the help: every account with its profile, and `--account`, `--account all` and `gws auth list`, which gws's own help no longer shows |
| `gws --version`, `gws schema ...` | untouched |
| `gws auth list` | prints the accounts as JSON, default first, each with its profile and config dir |
| `gws --account <email, profile, local part or dir> ...` | runs the call on that profile; `GOOGLE_WORKSPACE_CLI_ACCOUNT` does the same |
| `gws --account all <read>` | runs a read (`list`, `get`, `search`, `+triage`, `+read`, `+agenda` ...) on every account and prints one JSON envelope: `accounts` in profile order, plus `with_results`, `empty` and `failed`. With a text `--format` (`table`, `csv`, `yaml`) it prints each account's own output under a `== <account> (--account <profile>): results` line instead |
| `gws --account all <write>` | refuses with exit 3, runs nothing, and prints the one-account command for each account |
| any other unpinned call | one stderr line: which account answered, "1 of N", the others, and how to pick |
| an unpinned empty result or exit 1/2 | names the accounts not searched and prints `gws --account all <same call>` (empty) or one retry per account (failure) |
| an unknown `--account`, or `--profile` | exit 3 with gws's JSON error shape, listing the accounts |

Paste-ready commands name the profile (`--account work`), never the address. In the A/B
run below, a privacy guard on the shell refused `gws gmail users messages get --account
<address> --params ...` for holding the account's address. Prose labels keep the address,
so the agent still sees which mailbox is which.

A misspelled flag one edit from `--account` (such as `--acount`) is read as `--account`,
with a notice. When the stand-in runs gws, it drops the "Using keyring backend" line that
gws prints on every call. A new account gets its own profile:
`GOOGLE_WORKSPACE_CLI_CONFIG_DIR=~/.config/gws-<name> gws auth login`.

## gcloud

gcloud has `--account` and configurations, but a call without them runs as the active
account. Calls with `--account`, `--configuration`, impersonation, an access-token file
or the matching `CLOUDSDK_*` variables pass through untouched. So do version calls,
`config` other than the reads below, `auth` (apart from the token-printing commands),
`components`, and the commands that hand over to ssh or a tunnel (`ssh`, `scp`,
`start-iap-tunnel`, `connect-to-serial-port`), where a backgrounded ssh (`-- -f`) would
otherwise hold the call open. Otherwise:

- Help names the credentialed accounts first: which one is active, the others, and
  `--account=<account>` for one call.
- The identity calls an agent makes before it starts, `config list`, `config get-value`,
  `config get` and `info`, answer as the active account without saying any other is
  signed in. After a success they get the same line as help.

- A failure that looks like the wrong identity (reauthentication, refresh, permission
  denied, 403, invalid credentials) lists each other credentialed account with the same
  call plus `--account=...`. After a reauthentication or refresh failure, service
  accounts come first, since they never need an interactive login.
- A missing Application Default Credentials error lists
  `gcloud auth print-access-token --account=...` for each signed-in account.
- A successful `... list`, including `Listed 0 items.`, gets one line naming the other
  accounts, which may see different projects.

## aws

A call without `--profile`, `AWS_PROFILE` or static keys that fails with no credentials,
access denied or an expired or invalid token lists the configured profiles, each with
the same call plus `--profile=...`. Help (`aws help`, `aws s3 help`, `--help`) names the
named profiles first. A successful `configure list` or `sts get-caller-identity` without a
profile says it answered through the default credential chain and names the profiles.
The rest of `configure`, `login`, `sso` and `--version` pass through.

## Measured effect

On 2026-12-14, six fresh collector agents got the same read-only question: did a
confirmation email from a named vendor arrive? The only confirmation was in the second of
three signed-in mailboxes. A plain search in the default mailbox returned newsletters
that mention the vendor in passing, a plausible but wrong answer. Three agents had the
real gws and three had the stand-in, and the prompts differed only in a neutral
directory name.

| Arm | Found the email | Searched another mailbox |
| --- | --- | --- |
| real gws | 0 of 3 (all answered "no") | 0 of 3 |
| stand-in | 3 of 3 (date, sender and subject right) | 3 of 3, each straight after the first search |

The first search in the default mailbox returned results, so no empty-result hint fired.
The one line naming the other accounts was enough. Two agents used `--account all`, and one
looped `--account` over the three addresses. Two of the three then lost a body read to the
privacy refusal above, because the command named the address. That is why the commands now
name profiles.

The rerun on the profile-name build, two more agents with the same prompt, found the email
2 of 2 times. Both body reads named the profile (`--account <profile>`), and the guard
passed both. One of them asked `--account all` for `--format table` and got the JSON
envelope, which it could not read as a table. That is why a text format now prints each
account under its own header line.

On 2026-12-15 the same prompt, minus its PATH line, ran on the Gemini route (Gemini 4
Neon through agy). Two throwaway adapters served it, started from the live unit's
environment with their own port, state and log folders, lower process and queue limits and a
shorter stop timeout; only the stand-ins arm put `bin/accounts` first on PATH. Each arm had
three runs, set before the first one ran.

| Arm | Found the email | Profiles queried | gws calls | Seconds |
| --- | --- | --- | --- | --- |
| real gws (unit PATH as it was) | 0 of 3 (all answered "no") | default only | 37 to 47 | 300 to 307 |
| stand-ins first on the unit PATH | 3 of 3 (date, sender and subject right) | default, then `--account all`, then the profile that held it | 7 to 9 | 69 to 94 |

Every real-gws answer guessed that a separate team inbox might exist, and still said "no":
nothing on the host told it how to reach one. Every gws call in all six runs was a read.
Each real-gws run ended with a finished answer at about 300 s. Neither the test harness
(20-minute timeout), the adapter (it yields at 22 minutes) nor agy (no headless time limit)
stops a turn there, and the cause was not found, so that arm's call counts and times may
be bounded by something unmeasured.

On 2026-12-15 the first gws or gcloud call from each of the 10 most recent sessions that
made one was replayed verbatim, pipes and redirects included, with stdout and stderr on one
file as in a Claude Code tool shell. Before help and identity calls got their lines,
another account showed up in 1 of 10 replies. After, 5 of 10: the three gws help calls and
a `gcloud config get-value` joined the one unpinned read. Three calls were pinned to a
profile and stay quiet by design. Two merged stderr into `| head` and stay quiet under the
pipe rule above. Exit codes matched with and without the stand-ins on all 10. With the
stand-in lines removed, the output differed only where `command -v gws` printed the
stand-in's path, where `| head -40` kept one fewer help line, where gws's keyring notice
was dropped, and in a clock reading.

Following the same 10 sessions to their final answers, 1 of 10 stopped at a non-empty
result from the default account. Re-reading the same date window as the other two
profiles found nothing that would have changed its answer. The other 9 pinned every read
that mattered, swept all accounts, or caught an empty default result themselves. A
success line through `2>&1 | head` would need the stand-in to find who reads the pipe;
on this sample it would have changed no answer, so it was not built.

## Limits

- A hint on stderr is lost when the caller discards stderr. In 75 days of transcripts,
  57 of 400 unpinned gws calls used `2>/dev/null`.
- A success line is skipped whenever stderr joins the stdout pipe, even when only `head`
  or `tail` reads it for display.
- `--account all` covers reads only. A write always names its one account.
- Only Claude Code's Bash tool shells and agy's shell on the Gemini route get the
  stand-ins.

The owned wrappers make the same point in their own output: `resend-cli` names the other
bound accounts when it falls back to its default, and `stripe-api` lists its accounts in
its usage error and redirects `stripe-api GET /v1/...` to the account-first form.

Tests: `tests/test_account_standins.py` runs the real launcher against fake tools.
