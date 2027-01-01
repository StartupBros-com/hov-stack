# Data-source CLIs: gsc, ga4, discord-cli, resend-cli, dfs, exa-cli, firecrawl-cli, stripe-api, posthog-api, supabase-api, vercel, vastai, nebius, and fal-api

Detail demoted out of the always-loaded `CLAUDE.md` (2026-08-11). That
file keeps the routing decision and the measured traps — the facts that change
what an agent does. Everything here is either recoverable from the tool's own
`--help` or needed only when you are installing, debugging, or re-permissioning
the tools.

## Per-host configuration

Every per-host map lives in the overlay directory: `$HOV_STACK_OVERLAY`, else
`${XDG_CONFIG_HOME:-~/.config}/hov-stack`. Tools read maps only when a command
needs them. A missing map leaves aliases unresolvable; the diagnostic names the
map's path and its environment override. Help and unrelated commands do not
require a map.

- `ga4` and `gsc` resolve credentials from `--credentials`, then
  `HOV_STACK_GOOGLE_CREDENTIALS`, then `GOOGLE_APPLICATION_CREDENTIALS`, then
  `google-service-account.json` under `$CLAUDE_CONFIG_DIR` (default `~/.claude`).
  `ga4 --property` takes a positive numeric property id or an alias from the
  project map `ga4-properties.json`; override its path with
  `GA4_PROPERTIES_FILE`. The shape is in `config/ga4-properties.example.json`.
  An unknown alias exits 2. `ga4 --where` reports the map path and its aliases.
- `posthog-api PROJECT` takes a numeric id or an alias from the project map
  `posthog-projects.json`, overridden by `POSTHOG_API_PROJECTS_FILE`; see
  `config/posthog-projects.example.json`. The organization id comes from the
  map's `organization_id`, else `POSTHOG_ORGANIZATION_ID` or
  `POSTHOG_CLI_ORGANIZATION_ID`. Without one, the wrapper refuses with exit 2
  rather than let posthog-cli answer from the wrong project. `--projects`
  prints the map and its path.
- `discord-cli` guild commands require `--guild` or `DISCORD_GUILD_ID`.
  With neither they return a usage error. There is no built-in guild.
- `resend-cli` reads its exact-record binding from `RESEND_CLI_BINDINGS_FILE`,
  else `resend-bws-bindings.json` in the overlay; see
  `config/resend-bws-bindings.example.json`. This tree holds no bindings file.
  A missing file or an unbound record is `credential_unbound` (exit 3);
  a malformed file is `bindings_invalid` (exit 2).
- `vastai` reads an optional exact-record binding from `VASTAI_BWS_BINDINGS_FILE`,
  else `vastai-bws-bindings.json` in the overlay; see
  `config/vastai-bws-bindings.example.json`. Without one it lists the bws project.
- `supabase-api PROJECT` takes a 20-letter ref or an alias from the project map
  `supabase-projects.json`, overridden by `SUPABASE_API_PROJECTS_FILE`; see
  `config/supabase-projects.example.json`.
- `migration-apply.sh` and `migration-targets.sh` read the app map from
  `migration-targets.json`, overridden by `HOV_STACK_MIGRATION_TARGETS_FILE`.
  It may include `legacy_identities`; see `config/migration-targets.example.json`.
- `stripe-api ACCOUNT` takes a name from the account map `stripe-accounts.json`,
  overridden by `STRIPE_API_ACCOUNTS_FILE`; see `config/stripe-accounts.example.json`.
  Account `acme` reads its key from `STRIPE_RK_ACME`. Without a map no account
  is configured and every request is a usage error (exit 2); `--where` prints
  the map path and the configured names.

## Why a CLI and not an MCP server

MCP adds a protocol, a session lifecycle, and a third-party package between the
agent and the API: it breaks on SDK drift, must be reconnected per session, and
is unreachable from Codex, cron jobs, and shell scripts. (Claude Code subagents
and Workflow agents DO reach a session's MCP servers through ToolSearch --
verified 2026-09-04 -- so the CLI case is the other lanes, not subagents.) A
CLI shells out from anywhere, pins its own deps, and fails with a readable
stack trace instead of `-32000`. Precedent: `mcp-gsc` died on
`ModuleNotFoundError: mcp.server.fastmcp` (2026-08-03) while the credentials
behind it were perfectly fine.

## Command surface

Run `gsc --help`, `ga4 --help`, `discord-cli --help`, `dfs --help`,
`exa-cli --help`, and `firecrawl-cli --help` —
they are the authority and they do not drift. Notes that `--help` does *not*
give you:

- `gsc`: put `--json` **after** the subcommand (`gsc sites --json`); the
  before-subcommand form is silently ignored by the current parser. `gsc url`
  is URL Inspection. `gsc sitemap list|submit` — `submit` is the only call
  that requests the writable scope; every read stays `webmasters.readonly`.
- `dfs`: `--json` / `--limit` / `--location` are global and must come *before*
  the subcommand (`dfs --limit 5 backlinks <domain>`). Traffic estimates and
  keyword difficulty are only reachable through `dfs raw <endpoint>`, not a
  named subcommand.
- `exa-cli`: two verbs, `exa-cli search <query>` and
  `exa-cli contents <url-or-id>...`. `--json` and the other global flags
  (`--timeout`) are accepted before or after the subcommand, but only the
  after-subcommand form (`exa-cli search "<query>" --json`) is prompt-free —
  it's the form the per-verb `Bash(exa-cli search:*)` /
  `Bash(exa-cli contents:*)` allow entries match, so put global flags after
  the subcommand. `--where` prints the resolved credential source and exits
  without calling Exa, and never prints any part of the key; `--version` and
  `--help` also exit without resolving a credential. Every `--json` response
  carries `via` (`exa/search` or `exa/contents`) and `cost_usd` (Exa's
  `costDollars.total`) at the top level, with Exa's payload nested unchanged
  under `data`; a `contents` response additionally carries one `items[]` entry
  per requested URL or id (`status`, `cached`, and on error Exa's `tag` and
  HTTP status). Exit 0 when at least one item succeeded, 1 on a provider or
  credential failure, 2 on a usage error, 3 when the response is well-formed
  but no requested item succeeded. Cost per call rides in `cost_usd` on every
  response — Exa bills `/search` around $7 per 1k requests and `/contents`
  around $1 per 1k. Tests point the stub-selection env var `EXA_API_BASE` at a
  loopback host (`127.0.0.1`, `::1`, `localhost` only — any other value exits
  1 before a credential is even read); it has no effect outside a test
  harness.
- `resend-cli`: the vendor command comes first and vendor options after it
  (`resend-cli emails list --limit 20 --after <cursor>`); `--json` is added
  for you. `resend-cli <command> --help` is the vendor's own help. Sends need
  `--confirm-send`, other writes `--confirm-write`, deletes and key or
  signing-secret operations `--confirm-destructive`; `--api-key`, `--profile`
  and `--insecure-storage` are refused everywhere. See "Resend" below.
- Which provider answers which request shape (search, fetch, rendered scrape,
  map/crawl, extraction, code/issue search, papers, library docs), and the
  triggers for escalating: `harness/cc-mcp-architecture.md` → "Web
  retrieval routing".

## Incidents (demoted from `CLAUDE.md`, 2026-09-21, dotfiles#1286)

- **GSC row-limit truncation.** In a measured incident,
  a page reporting thousands of impressions returned query rows
  totalling **22** when derived from a `page,query` pull; `--page` returned
  hundreds of queries and most of the impressions.
- **DataForSEO stale-credential misdiagnosis.** Demoted from
  `CLAUDE.md`: "On 2026-08-05 an agent grepped for the second pair,
  got a 401, and concluded the account was dead while the working credential
  sat four lines away in the same file."

## firecrawl-cli

`firecrawl-cli` is a thin capability wrapper over the official
`firecrawl` CLI, available to Claude Code, Codex, subagents, cron, and shell
scripts. Claude Code's Firecrawl MCP was retired on 2026-09-13 (#1178). Use
`firecrawl-cli capabilities --json` for the live flags, costs, limits, and
exit dictionary; it makes no vendor request.

| Verb | Use |
|---|---|
| `fetch <path-or-url>` | Parse a local document or scrape a URL; optional `--schema`, `--schema-file`, or `-Q` / `--query` for extraction; `--max-age <ms>` bounds staleness (0 forces a live fetch; URLs only); `--format <list>` replaces the default summary with vendor formats |
| `extract <path-or-url>` | Fetch with a required schema or question; a `-Q` question returns the vendor's plain-text answer as `data.answer`, charged the 5-credit extraction estimate (25 for a local file) and corrected from the balance read (a URL question billed 5 on 2026-10-30, dotfiles #2123) |
| `shot <url>` | Capture a screenshot |
| `act <url>` | Scrape after browser actions supplied with `--actions` or `--actions-file` |
| `agent <prompt-or-job-id>` | Run extraction, or use `--status`, `--wait`, or `--cancel` for a job; try cheaper `fetch --schema` first and bound jobs with `--max-credits` |
| `interact <text-or-stop>` | Prompt or stop a browser session; always pass an explicit `--scrape-id <id>` returned by `fetch` |
| `search <query>` | Discover pages; bound results with `--limit` (1–100); filter with `--categories pdf,developer,gov` (`github` was removed in vendor 1.26.x; `gov` cannot be combined with another category; `research` keeps web results to research-affiliated sites, under `data.web`, not the paper index: vendor 1.30.0's help says so and a live keyless search on 2026-11-20 agreed, although Firecrawl's docs had announced a move to the paper index and a `data.research` bucket from 2026-11-16, which the wrapper also reads; papers go to `raw -- research search-papers`), `--sources web,images,news,alexandria` (`alexandria` needs a key, see Alexandria below), `--tbs qdr:h\|d\|w\|m\|y`, and `--location "<place>"`; the envelope's `search_id` feeds `raw -- search-feedback <id>`; no results exits 0 with empty buckets and a stderr hint (an empty news search billed 0 on 2026-10-30, dotfiles #2123) |
| `gov <query>` | Search US statutes, regulations, codes, court opinions, and agency publications; filters `--jurisdiction`, `--court`, `--court-type`, `--cites`, `--domain`; `--limit` 1–100; free and keyless |
| `developer <query>` | Search issues, merged PRs, READMEs, and curated docs with matched passages; filters `--types`, `--repos`, `--sources`, `--skills-only`, `--passages`, and the repository attribute flags; `--limit` 1–100; free without a key; with one, `--limit` 10 or less tries keyless first and a keyed run costs 2 credits per 10 results |
| `map <url>` | Discover site URLs; bound results with `--limit` |
| `raw -- <vendor-args>` | Pass vendor arguments unchanged; includes research, crawl, and monitor; add vendor `--json` after `--` for `research` and `search`, never for `crawl` or `monitor`, which print JSON by default and reject `--json` |
| `capabilities` | Inspect the contract without vendor contact |
| `budget` | Inspect budget availability without vendor contact |

- **Canonical flag order:** global flags go after the verb, for example
  `firecrawl-cli fetch <url> --json --timeout 60`. For passthrough, put wrapper
  flags before the separator and vendor flags after it:
  `firecrawl-cli raw --json -- research search-papers "<query>" --json`.
  Crawl and monitor are raw-only and take no vendor `--json`:
  `firecrawl-cli raw --json -- crawl <url> --limit 10 --wait`.
- **Raw cost:** a raw call whose output reports `creditsUsed` for finished work
  is charged that amount, 0 included: the job status is `completed`, `failed` or
  `cancelled`, or the output names no job status (a synchronous scrape or
  search). The amount is held for 30 minutes, then settles as reported. A
  two-page `crawl --wait` billed 2 credits on 2026-10-30 and now costs the
  session 2 (dotfiles #2117). Every other raw call holds 100 credits (the bounded-crawl
  reservation) of the 300-credit session allowance and counts all 100 as spent
  30 minutes later: a started or still-running job, a status the wrapper cannot
  read, and output with no reported cost, which includes keyed `research` (a
  `search-papers` call billed nothing that day and still took 100). Three such
  calls exhaust a session, so use a shaped verb where one exists. Exactly
  `<verb> --help` (one vendor work verb such as `scrape`, `search` or `crawl`,
  then `--help`, nothing else) prints the vendor's local usage, reads no
  balance and holds nothing; `-h`, any added argument, and a verb the wrapper
  does not list (`LOCAL_HELP_COMMANDS`) keep the hold.
  `research search-papers` goes keyless first (`search-github` no longer exists in vendor 1.26.25) and holds
  nothing when the free tier answers (next bullet).
- **Free-first keyless routing (dotfiles #2118):** an eligible call tries Firecrawl's
  free keyless tier first, with or without `FIRECRAWL_API_KEY`: the vendor runs
  with `FIRECRAWL_API_KEY` and `FIRECRAWL_API_URL` removed from its
  environment, and API-direct `developer` sends no Bearer. Eligible: `fetch` or
  `extract` of a URL to `summary`, `markdown`, `links`, or `html`, a schema
  alone, or a `-Q` question alone; `shot`; a PDF to `summary` or `markdown`
  with no question; `search` over `web` or `images` sources and the `research`
  category at `--limit` 10 or less; `developer` at `--limit` 10
  or less (any limit without a key); and `raw -- research search-papers`. The 2026-10-30 probes found those answers equal to keyed
  ones; format combinations and a nonzero `--max-age` were admitted by design,
  not probed. A keyless answer spends nothing, takes no reservation, and adds a
  `degraded` note starting `keyless: ` (plain output stays bare; `developer`
  keeps its `keyless developer search:` note, which wraps plain output as it
  always has). When the free
  tier refuses (rate limit, auth, quota, or the vendor login menu), a keyed
  call runs once through the normal budget, and a rate-limit refusal keeps
  eligible keyed calls keyed for the window it states (`keyless_cooldown`,
  default 3600 seconds, when it states none; 6 hours at most), recorded in
  `~/.claude/state/firecrawl-cli/keyless-cooldown.json`. Without a key, the
  refusal exits 1 as `keyless_rate_limited` with the retry time. The allowance
  is small: about 15 calls on 2026-10-30, then a refusal whose `Retry-After`
  was about 3.8 hours. `FIRECRAWL_CLI_KEYLESS=0` turns routing off; a stored
  vendor login or a non-default `FIRECRAWL_API_URL` keeps vendor calls keyed
  (the default spelled with a trailing slash or capitals counts as the default).
  A keyless `fetch` scrape_id may not resolve in keyed `interact`, so refetch
  with `FIRECRAWL_CLI_KEYLESS=0` before an interact session.
- **Firecrawl Local tier (hov-stack #807):** when the pinned `firecrawl-local`
  0.1.1 is installed, a `fetch` of an http(s) URL to `markdown`, `html`,
  `rawHtml` or `links` (`--full` or an explicit `--format`; no `--schema`,
  `-Q` or userinfo) runs on this machine first, before the keyless leg: no
  credits, no reservation, and a `degraded` note `local: served by Firecrawl
  Local 0.1.1 (<engine>); no credits spent` (plain output stays bare). The
  default `fetch` asks for a server-side summary, which only the cloud makes,
  so it runs on the cloud. When the session budget or the account floor
  refuses that summary (both refuse before any spend), the wrapper asks the
  tier for the page's `markdown` in its place: exit 0, a first note `local:
  summary not run (<refusal>); returned the page's markdown in its place; for
  the summary: <remedy>`, and the body bounded like any fetch without
  `--full`. Every other summary failure, `--cloud`, and a page the tier cannot
  serve keep the refusal as it was, the last with a `local: could not return
  the page instead: <why>` note. The scraper runs with `--public-only`, `-c 1` and
  an environment built from nothing (`PATH`, a scratch `HOME`/`TMPDIR`/
  `FIRECRAWL_LOCAL_HOME`, `FIRECRAWL_CLOUD=off`): no key, API URL or proxy
  variable reaches it. A private, loopback or metadata target is refused (exit
  1, `local_blocked_target`) and never sent to the cloud, whether the fetch or
  Chrome's guard refused it; fail-closed, every `BLOCKED_TARGET` is refused
  except four whole messages that say nothing about where the target is (a
  non-http scheme, URL credentials, no host, the redirect cap). Its
  `next_action` is the same call with `--cloud`, for a name that only looks
  private here (split-horizon DNS, a VPN). A page the site refuses this
  machine, an HTTP 400+ answer, a result missing a requested format (a PDF
  gives only `markdown`, a text or JSON page only `markdown` and `rawHtml`),
  an empty result, a failed, killed or timed-out run (30 s or `--timeout`,
  whichever is less) falls through to the keyless-then-keyed ladder with a
  `local: <why>; ran on Firecrawl` note. The scraper flags a bot-check page
  from its markdown, so the wrapper always asks it for `markdown` and drops it
  from the result when the call did not. The first pass hides
  Chrome; a page that builds its content with JavaScript reruns in Chrome only
  while it holds one of the host's browser slots (a non-blocking `flock` under
  `<state dir>/local-browser/`, `FIRECRAWL_CLI_LOCAL_BROWSER_SLOTS`, default 1,
  at most 8; a browser page peaked near 2 GB in the vet), and falls through at
  once when every slot is busy. The scraper inherits the slot, so a killed
  wrapper frees it only when the render ends. Known silent local losses (the
  vet's blind judge): code blocks collapsed onto one line, dropped list items
  or math variables, a kept cookie banner. A page that looks mangled is
  refetched with `--cloud`, which skips the tier. `FIRECRAWL_CLI_LOCAL=0` turns
  it off; `FIRECRAWL_CLI_LOCAL_BIN` names the binary, else
  `~/.local/share/firecrawl-local/bin/firecrawl-local`, else `firecrawl-local`
  on `PATH`. Install: `cargo install --locked --root
  ~/.local/share/firecrawl-local --git https://github.com/firecrawl/firecrawl
  --rev dc37f52f9670be4ef3077f97f31096b2d0657205 firecrawl-local`; that root
  keeps it off `PATH`, so agents reach it only through the wrapper (run bare,
  its default cloud mode `auto` can send pages to Firecrawl's cloud). Upstream
  publishes no release for it, so there is no checksummed download and
  `/hov-setup` does not offer it. `--version` proves 0.1.1, not the commit; a
  binary reporting another version is skipped with a note on every call, and
  `scripts/firecrawl-cli-drift-audit.py` reports it. `firecrawl-cli capabilities --json` reports
  the tier under `local`. Out of scope: `map` (Firecrawl Local's `map` has no
  `--public-only`), `crawl`, `serve`, `mcp`, `init`, `login`. Before moving
  the pin, run `FIRECRAWL_LOCAL_LIVE_TEST=1 bash
  tests/firecrawl-local-live.test.sh` (zero cloud connections, the browser
  and redirect guard, peak memory) and redo the vet's 39-page coverage
  comparison by hand, the one check with no committed runner
  (`docs/vets/2026-11-19-firecrawl-local-harness-vet.md`).
- **API URL and redaction (hov-stack #805):** every verb honors
  `FIRECRAWL_API_URL` only over https or plain http to a loopback host, with no
  userinfo, backslash or control character (Python and the vendor's Node parser
  read those differently); anything else exits 4 before any credit read or
  vendor process, because keyed vendor calls inherit it with the key beside it. Output redacts the exact key
  (`FIRECRAWL_API_KEY`, `--api-key`, `-k`, `--token`) everywhere. The pattern
  rules (Bearer values, `fc-` and JWT-shaped strings, `-k` and `--token`
  values, keyless claim links) apply to errors, stderr, warnings and every
  other field, but not to page content: `markdown`, `html`, `rawHtml`,
  `summary`, `links`, `metadata`, titles, descriptions, developer passages,
  abstracts and extraction `json`. A docs page that says "bearer tokens" or
  shows a sample key comes back as written. A failed call's payload, and a
  failed item in a partial result, keeps every pattern.
- **Government and Developer indexes:** `firecrawl-cli gov` and `firecrawl-cli developer`
  are API-direct (`POST /v2/search/gov` and `/v2/search/developer`). They need no
  vendor binary or version, work keyless, send `FIRECRAWL_API_KEY` as a Bearer
  header when it is present (higher rate limits), honor `FIRECRAWL_API_URL` only
  over https or to a loopback host, refuse redirects, and share the envelope,
  failure shapes, and redaction with every other verb. `gov` is free
  (`credits_spent` 0, no credit read, no reservation). `developer` keyed
  reserves 2 credits per 10 results and reads credit-usage before and after;
  keyless is ledger-free and the envelope's `degraded` names the unchecked
  account floor. Enum and bounds errors exit 4 before any network call; an API
  400 exits 1 and carries the API's own message. Results live in
  `data.data.web[]` for `gov`, and in `data.results[]` plus `partial` for
  `developer`; the `repos` / `sources` echoes appear only when `--repos` or
  `--sources` is passed. Developer ids are `doc:`, `issue:`, `pull_request:`,
  `readme:`, and, with no `--types`, possibly `web:` pages (forum threads,
  blogs, docs mirrors): on 2026-10-30 they were 14 of the 40 results from four
  untyped calls and none from five typed ones. `coverage`, when the API sends it,
  says why a type is missing; it was absent from all 12 responses observed on
  2026-10-30, so infer a missing type from `--types` and the id kinds returned.
  `gov` covers US material only; an excerpt can be a historical version or bill
  text, so verify before citing, and no results does not mean no law.
- **`search --categories developer`:** still goes through `POST /v2/search`
  (the wrapper's choice; vendor 1.26.25 accepts the category itself, so firecrawl/cli#222 is moot),
  still needs `FIRECRAWL_API_KEY`, and returns the web-result shape with no
  filters or passages. Prefer the `developer` verb; keep the category for
  weighing developer sources inside a web search. Every other category goes
  through the vendor CLI.
- **Alexandria:** Firecrawl's provider catalogue (SEC EDGAR, FRED, CourtListener,
  FEC, SAM.gov, Companies House, and about 380 more) is reachable on vendor
  1.26.25 through `raw` and `search --sources alexandria`; no dedicated verb
  wraps it. Discovery needs an API key and execution bills per capability.
  `search --sources alexandria` is refused before any credit read when there is
  no `FIRECRAWL_API_KEY` and no stored vendor login, and is never tried keyless.
  With a key, every vendor `search` also adds alexandria and its tool discovery
  on its own. Discovery-only raw calls (`find-tools`, `list`, `list-tools`,
  `find-skills`, `read-skill`, `alexandria list`, `alexandria terms` and its
  `show`) are charged 0 and hold nothing: a live `find-tools` on 2026-11-08
  reported `receipt.creditsUsed` 0 and no `creditsCost`. An executing raw call
  (`raw -- scrape --alexandria <provider>/<capability> --options '{...}'`) is
  charged the `data.creditsCost` it reports, else the bounded-crawl hold;
  `alexandria feedback` also keeps the hold. Not verified: an executing call
  against a live provider, and what the automatic alexandria source adds to a
  keyed search (the account sat below the 200-credit floor on 2026-11-08, so
  the wrapper refused every keyed call before spending).
- **JSON envelope:** `ok`, `surface`, `verb`, `credits_spent`,
  `credits_remaining`, `budget_remaining`, `degraded`, `error`, and `data`.
  Unavailable credit values may be null; `error` supplies a code, message,
  and `next_action`. Exit codes: **0** success; **1** vendor or provider error;
  **2** transient auth or provider failure (back off); **3** budget refused;
  **4** usage error; **5** code mode refused; **6** partial success.
- **Budget:** the default session allowance is 300 credits; unattended calls
  use the daily bucket (default ceiling 1,000). A refusal is exit 3; cron
  callers must alert on it themselves. `--raise-budget <credits>` requires
  `--reason "<reason>"` and increases the session or unattended day bucket
  within the cumulative daily raise bound (default 500). Ledger state lives
  under `~/.claude/state/firecrawl-cli/`; `capabilities --json` lists the
  budget settings and their environment overrides.
- **Account balance:** a refusal because the Firecrawl account is below the
  floor (an overdrawn account reports a negative `remainingCredits`) names the
  balance and the operator remedy, a top-up or the billing-cycle reset, never
  `--raise-budget`, which lifts only the session or day bucket. A keyed
  `developer` refusal also names the keyless rerun,
  `env -u FIRECRAWL_API_KEY firecrawl-cli developer ...` (dotfiles #2105), except after
  a keyless refusal or during its cooldown, when that rerun would fail too.
- **Vendor binary:** the vendor-backed verbs (fetch, extract, shot, act, agent,
  interact, search, map, raw) and the pre-call credit read run the vendor
  `firecrawl` CLI, last checked against 1.29.0 (`vendor_version` in
  `bin/firecrawl-cli-verbmap.json`, a record, not a pin). Nothing in this repo
  installs it; reinstall with `pnpm add -g firecrawl-cli@latest`, with pnpm's
  global bin directory (`pnpm bin -g`) on PATH. Install order on a fresh host:
  vendor first, wrapper second. `scripts/firecrawl-cli-drift-audit.py`, run by hand, warns when `firecrawl-cli` is on PATH and
  `firecrawl` is not, and stays dormant when neither is; with both, it compares
  the verb map to the vendor's live help. The 2026-10-28 wipe removed it without a trace (dotfiles #2105).
  With no `FIRECRAWL_API_KEY` and no stored vendor login, the vendor prints its
  interactive login menu instead of JSON (1.19.26) or exits 1 with `Not
  authenticated` on stderr (1.26.25, probed 2026-11-08); the wrapper reports
  `credentials_missing` (exit 1, not retryable) and names the remedy: set the
  key in that process's environment, or run `firecrawl login` once on the host.
  Free-first-eligible calls never reach that read: they run keyless.
- **Vendor self-update:** from 1.27.0 a global install updates itself
  (firecrawl/cli#359). Any command except `update` can start a detached worker
  when its cached release check is stale; the worker installs a new release 24
  hours after this host first sees it, within the installed major version
  only, into `~/.firecrawl/versions/` with `npm install --ignore-scripts`, so
  npm must be on PATH, and the next run uses it. `pnpm ls -g` keeps showing the
  release pnpm installed; `firecrawl --version` shows the one that runs. A new
  major needs the reinstall above. It stays off under `FIRECRAWL_NO_AUTO_UPDATE`,
  `FIRECRAWL_NO_UPDATE_CHECK`, `CI`, or after `firecrawl update --disable-auto`;
  `firecrawl update --rollback` restores the previous release and also turns
  updates off. `firecrawl-cli raw` refuses `update`, so an agent cannot roll
  back or stop updates unseen; the operator runs it directly. When a release
  changes the help the verb map covers, the drift audit reports the drift until the map
  is updated.
- **Interaction:** never rely on an implicit last session. Both
  `firecrawl-cli interact "<prompt>" --scrape-id <id> --json` and
  `firecrawl-cli interact stop --scrape-id <id> --json` require the ID.
  Code mode (`--code` with optional `--node`, `--python`, or `--bash`) needs
  `--allow-code-exec --reason "<reason>"` on that invocation; consent is never
  persisted. The same gate applies to raw interact code calls.
- **Gate scope:** the budget gate covers every paid Firecrawl call (`gov`,
  keyless `developer`, and every free-first keyless call are free and outside
  the ledger by design) and the
  code-mode gate every code call; the MCP that once bypassed them is retired
  (#1178).
- **Local documents and output:** PDFs use the `papers` skill's local
  extraction first and `firecrawl-cli fetch <path>` only on failure; all
  other local document formats use `firecrawl-cli fetch <path>` first.
  Two or more URLs through the vendor CLI write into the working directory;
  the wrapper fans out `fetch`, `shot`, and `act` one URL at a time. Raw is
  true passthrough and can retain vendor file effects.
- **Configuration:** `~/.config/firecrawl-cli/` belongs to the vendor; the
  wrapper never writes it. Credential details are in the Firecrawl
  two-credential paragraph below. For removal, see the rollback paragraph
  under [Install mechanics](#install-mechanics).
- **Sandboxes with a read-only home:** the ledger lives under
  `~/.claude/state/firecrawl-cli/` and `FIRECRAWL_CLI_STATE_DIR` relocates it.
  A root that cannot be created refuses with exit 4 naming that variable, never
  by dropping the ceiling. Codex's `auto` profile mounts `$HOME` read-only, so
  spell delegated calls as
  `FIRECRAWL_CLI_STATE_DIR=/tmp/firecrawl-state firecrawl-cli <verb> …`, or add
  the default directory to that profile's `writable_roots` to share one day
  bucket with the rest of the host. The vendor's throwaway working directory
  falls back to the system temp location on its own.

## GA4 and Discord: on-demand access

`ga4` replaces routine Analytics MCP startup and goes past it: named reports plus
the full Admin API (below). It uses `google-auth` from the existing disposable GSC
venv and fixed Google REST endpoints; no additional service-account key, login or
BWS materializer is needed. A plain API key cannot authenticate private GA reports.
Recreate the existing venv per `bin/gsc` if necessary; `ga4 --help`,
`--version` and `--where` work without dependencies or credentials.

```bash
ga4 accounts
ga4 metadata --property "$PROPERTY"
ga4 report --property "$PROPERTY" --request /tmp/traffic-report.json --limit 100 --offset 0
ga4 realtime --property "$PROPERTY" --request /tmp/realtime-report.json
```

Use native Data API JSON in the request file, for example:

```json
{"dateRanges":[{"startDate":"7daysAgo","endDate":"yesterday"}],"dimensions":[{"name":"pagePath"}],"metrics":[{"name":"sessions"}],"orderBys":[{"metric":{"metricName":"sessions"},"desc":true}]}
```

Choose a positive numeric property id or an alias from the project map described
above. Set `PROPERTY` in the examples to that explicit selection.
The CLI preserves filters, comparisons and other native report fields, returns
raw API JSON, warns when rowCount exceeds the returned slice and exposes offset
pagination. Admin lists return nextPageToken; use page-token to continue.
Historical conversions reports become ordinary reports using eventName and
supported eventCount/keyEvents metrics; inspect metadata rather than inventing a
special conversions endpoint. Property details, custom definitions, Google Ads
links and metadata are named read commands; they mint `analytics.readonly`. HTTP
failures do not print response bodies or bearer tokens, and redirects are refused.

`ga4 admin METHOD PATH` is the whole Admin API: create, update, archive and
delete custom definitions, key events, data streams, retention settings, product
links and access bindings. The host is fixed. PATH is a relative resource path
under `accountSummaries`, `accounts` or `properties`, with one optional trailing
`:customMethod`; property aliases resolve in it. `--body FILE|-` carries native
JSON for POST and PATCH, `--query KEY=VALUE` repeats (updateMask, pageSize,
pageToken, filter) and `--api v1alpha` reaches methods not yet in v1beta. GET
mints `analytics.readonly` plus `analytics.manage.users.readonly`; POST, PATCH
and DELETE mint `analytics.edit` plus `analytics.manage.users`. A write is sent
once and never retried, so after a timeout or an HTTP 5xx read the resource
before repeating it.
`ga4 --where` lists the scopes, map path and aliases.

```bash
ga4 admin GET properties/<property-id-or-alias>/customDimensions --query pageSize=200
ga4 admin GET accounts/<account-id>/accessBindings --api v1alpha
ga4 admin PATCH properties/<property-id-or-alias>/dataRetentionSettings --body /tmp/retention.json --query updateMask=eventDataRetention
```

What a call may do depends on the service account's GA4 role. In a read-only
probe on 2026-10-05, one account allowed access-binding reads while another
returned 403 on account-level calls but 200 on property-scoped change history.
Property editing rights do not imply account user-management rights; an account
Administrator must grant the latter. No live write confirmed those roles.

`discord-cli` is a stdlib-only request client, with no Gateway connection or
resident process. Named commands cover the observed guild/channel/message reads,
roles, scheduled events and member search, and message send/edit/delete;
`discord-cli api METHOD PATH` reaches the rest of the bot REST API. Token
resolution is `DISCORD_BOT_TOKEN` (legacy `DISCORD_TOKEN`) -> canonical BWS bot
token -> parsed `~/.secrets`. It keeps the existing bot identity; OAuth client
secrets are not bot tokens. BWS lookup and 429 retries are bounded. `--where`
reports source candidates without opening credentials or querying BWS. Requests
use a fixed v10 origin and refuse redirects. Only named reads and `api GET`
receive Bash permission grants. The registered WhatsApp shell guard also asks
for approval, bypass mode included (there it refuses instead when the same
command also writes a file), when a command runs `discord-cli
send|edit|delete`, `discord-cli api` with any method other than a literal `GET`,
or a verb or api method it cannot read literally (a variable, a substitution, a
shell wrapper, `eval` of a held string, a method xargs supplies, an expansion
among the options before it). `python -m discord_cli` and abbreviated options
such as `--time 5` count the same. Two forms of a write verb do not prompt: its
`--help`, and a `send` or `edit` whose channel id is written out and listed in
the overlay's `discord-no-ask-channels`; a `delete` is asked about (or refused,
as above) in every channel. It passes
reads, `api GET`, unknown verbs, file operations, searches,
git and commit messages that only name the CLI. Renamed copies, `python -c`, a script read from stdin and raw
authenticated API calls are outside that recognizable-command boundary.

```bash
discord-cli channels
discord-cli messages <channel-id> --limit 50
discord-cli message <channel-id> <message-id>
# Only after explicit human authorization:
discord-cli send <channel-id> --content-file /tmp/message.txt --confirm-write
```

`discord-cli api METHOD PATH` covers threads, reactions, pins, moderation,
channel/role/member/webhook/automod administration and the audit log. METHOD is
an uppercase `GET`, `POST`, `PUT`, `PATCH` or `DELETE`. PATH is a route relative
to `https://discord.com/api/v10`; an origin, scheme, `.` or `..` segment, encoded
dot or slash, `?`, `#` or empty segment fails at parse time, so percent-encode an
emoji in a reaction route or use its `name:id` form. `--query KEY=VALUE` repeats;
`--body FILE|-` carries a JSON object or array (1 MiB at most) for non-GET
methods. A non-GET call needs human authorization and `--confirm-write`, checked
before the body file, a credential or the network is touched. It is sent once:
only a 429, which Discord did not process, is retried, so after a timeout, an
unreadable response or an HTTP 5xx read the resource before repeating it. A
body-less `PUT`, `POST` or `PATCH` goes out with `Content-Length: 0` and no content
type; no live Discord write has exercised that yet. Bodies are JSON only: there
is no multipart file upload and no `X-Audit-Log-Reason` header, so moderation
calls record no audit-log reason. Bot permissions still bound what succeeds.

```bash
discord-cli api GET /guilds/<guild-id>/audit-logs --query limit=50
discord-cli api GET /channels/<channel-id>/threads/archived/public
# Only after explicit human authorization:
discord-cli api PUT /channels/<channel-id>/messages/<message-id>/reactions/%F0%9F%91%8D/@me --confirm-write
discord-cli api POST /channels/<channel-id>/threads --body /tmp/thread.json --confirm-write
```

Response reads check the total time budget between exposed chunks and clamp
standard urllib socket idle timeouts. DNS, headers, and chunk framing follow
urllib blocking behavior and can extend elapsed wall time.

Message lists are a single bounded page; continue with before/after/around
message-ID cursors. Bot permissions/intents still determine what is visible.
Named message writes require human authorization and `--confirm-write`, consume
a content file, and disable automatic mentions. An `api` message body is sent as
written, so include `"allowed_mentions": {"parse": []}` to keep that default.
The larger Discord admin MCP remains available by deliberate project-scoped
opt-in from its existing checkout for its curated operations (its
`src/operations.json`); `discord-cli api` reaches the same REST surface without
it. To opt a repository in, add this server to that repository's `.mcp.json`; the
token stays an environment reference:

```json
{"mcpServers":{"discord":{"command":"/home/user/SITES/discord-mcp/.venv/bin/python","args":["-m","src.server"],"env":{"PYTHONPATH":"/home/user/SITES/discord-mcp","DISCORD_GUILD_ID":"000000000000000000","DISCORD_BOT_TOKEN":"${DISCORD_BOT_TOKEN}"}}}}
```

`scripts/cli-supersedes-mcp-audit.py`, run by hand, reports that registration
unless the run names `discord` as an exception. Its maintenance timer and
`discord-notify.sh` webhook alerts are separate and remain intact.

The server has no write confirmation of its own. If the opt-in should prompt
before writes, put `mcp__discord__discord_execute` in that repository's
`permissions.ask` in the same change. `mcp-retirement.py` leaves that repository's approvals, local
registrations and permission entries alone while its `.mcp.json` registers the
server, but still prunes the global `mcp__discord__` grants in
`~/.claude/settings.json`.

Shadcn's MCP has no observed retained transcript use and is retired from default
startup. Use the ordinary shadcn CLI when a UI task requires it.

### Retirement and activation

The owning repository changes `.mcp.json`; dotfiles supplies CLI links, routing,
grants and the retirement scan. Activate the dotfiles CLI release before
merging the dependent members app registration PR. Existing sessions keep their
startup-time tool connections; these source changes do not reclaim their RAM.
Do not stop attached servers to accelerate reclamation while agents are working.

Runtime `settings.json` is intentionally not overwritten by sync, and
`~/.claude.json` is excluded from sync. Preview targeted cleanup explicitly:

```bash
python3 ~/.claude/scripts/mcp-retirement.py \
  --file ~/.claude/settings.json --file ~/.claude.json \
  --file ~/SITES/acme-app/.claude/settings.local.json \
  --file ~/SITES/acme-site/.claude/settings.local.json
```

Preview is read-only. In a quiet window after installing both replacement CLIs,
repeat with `--apply --quiescent`. It validates every target before writes, saves
mode-600 originals in a mode-700 backup directory, preserves unrelated JSON,
and compares the original immediately before replacing it atomically. This is
not a transaction across files or a lock on other applications: a competing
writer can race the comparison, so never apply beside the running fleet.

A project whose own `.mcp.json` still registers a retired server keeps that
server's approvals, local registrations and permission entries, in its
`<repo>/.claude/settings*.json` and in its `~/.claude.json` project entry. The
plan prints each one as `kept ... (registered in <repo>/.mcp.json)`; an
unreadable `.mcp.json` keeps every retired server for that project. That covers
repositories whose local agents or workflows still use the retired servers,
including the members app until its registration change merges. Re-run the plan after a repository drops its
registration to prune what it kept. A `<repo>/.mcp.json` passed as `--file` is
the registration itself and is pruned regardless. Shielding inherits the retirement scan's
key matching, so any `discord-*` or `google-analytics-*` key in a project's
`.mcp.json` shields that server there.

The migration only removes retired entries; it adds no grants, and sync never
merges `permissions.allow` into the runtime file. Without the next step a
non-bypass session prompts for every `ga4` and `discord-cli` call. In the same
quiet window, append the tracked grants that the runtime file lacks (idempotent;
other keys and entries are untouched), review the diff, then move it into place (run from the hov-stack checkout root, the directory `./setup` ran from):

```bash
jq --slurpfile t settings.json '
  .permissions.allow += ([$t[0].permissions.allow[]
    | select(test("^Bash\\((ga4|discord-cli) "))] - .permissions.allow)
' ~/.claude/settings.json > /tmp/settings.next.json
diff ~/.claude/settings.json /tmp/settings.next.json
```

`ga4 admin DELETE` is deliberately not granted, so it still prompts outside
bypass mode. That is a narrow gate, not a destructive-action gate: POST and
PATCH are granted, and they carry archive custom methods, access-binding
creation and batch changes. The agent's own confirm-before-destructive rule
covers those.

`cli-supersedes-mcp-audit.py` checks suffixed registrations/grants, project settings and global
project approval arrays. GA/Discord retirement becomes active when its CLI is on
PATH; shadcn is checked unconditionally. A deliberate advanced Discord MCP
coexistence is an explicit audit exception, not justification to re-enable it by
default. Backups contain runtime credentials and stay host-local; never commit them.

References: [Google runReport](https://developers.google.com/analytics/devguides/reporting/data/v1/rest/v1beta/properties/runReport),
[Admin API v1beta](https://developers.google.com/analytics/devguides/config/admin/v1/rest),
[GA4 roles](https://support.google.com/analytics/answer/9305587),
[Discord authentication](https://docs.discord.com/developers/reference),
[Discord rate limits](https://docs.discord.com/developers/topics/rate-limits).

## Resend: the official CLI behind an exact-record BWS credential

`resend-cli` (dotfiles#1741) is a thin operator wrapper over the official
`resend-cli` npm package (https://resend.com/docs/cli), pinned to 2.23.0 and
installed by `scripts/resend-cli-install.sh` into
`~/.local/lib/resend-cli/v2.23.0`, a private pnpm prefix that never joins
PATH. The wrapper decides three things from argv alone — whether the command
may run, which confirmation flag it needs, and whether it needs the
credential — and then `execve`s the vendor binary, so argument parsing, JSON
output, cursor pagination (`--limit` 1–100, `--after`, `--before`) and exit
codes are the vendor's, unchanged. It is not an API reimplementation and
there is no Resend MCP server.

- **Credential:** only `RESEND_API_KEY_MAIN` (the primary account key,
  canonical in BWS), fetched by
  one `bws --color no secret get <uuid> -o json` against the exact record
  named in the overlay binding file (see Per-host configuration); the response's `id`,
  `key` and `projectId` must all match the file before the value is accepted,
  and the value is shape-checked and never printed. There is no fallback to
  `RESEND_API_KEY` in the environment, to `resend login` caches or to a
  secret-list search, and the wrapper never creates, rotates or deletes keys.
  The bindings file names the MAIN record by its exact secret UUID (an
  identifier, not a secret); with the slot empty or removed, every
  credentialed command exits 3 with `credential_unbound` rather than
  searching. The machine token comes from `BWS_ACCESS_TOKEN` or
  `~/.config/bws/token` and reaches only the bws child.
- **Distinct failures:** `credential_unbound` (exit 3) is not
  `bws_unavailable`, `bws_timeout`, `bws_failed`, `bws_missing_bootstrap`,
  `bws_identity_mismatch` or `credential_invalid` (exit 1), and none of those is the provider's scope denial, which is the vendor's
  own `{"error":{"code":"restricted_api_key"}}` with the vendor's exit 1
  passed through. Usage-class refusals exit 2: `unsupported_command`,
  `unlisted_command`, `confirmation_required`, `forbidden_flag`, `usage`.
  Wrapper errors are `{"ok": false, "error": {"code", "message", ...}}` on
  stdout; vendor output is whatever the vendor prints.
- **Tiers** (every leaf of `resend commands` at the pin is classified; the
  fixture test fails on drift): named reads — every `* list|get` outside
  the refused groups,
  `emails metrics|attachments|attachment`, the `emails receiving` reads,
  `broadcasts recipients|clicked-links`, `contacts segments|topics`,
  `segments contacts`, the `webhooks events` reads, `domains claim get`,
  `usage`, `api-keys list` (ids and names only), `oauth-grants list` — run
  as-is. `emails send|batch`, `emails receiving forward`, `broadcasts send`,
  `events send`, and `broadcasts create` with the vendor's `--send` or
  `--scheduled-at` option (the wrapper escalates that write to a send, so
  `--confirm-write` alone is refused) need `--confirm-send`; other creates, updates, cancels,
  verifies, publishes and replays need `--confirm-write`; every `delete`,
  `suppressions batch remove`, `api-keys create|update|delete`,
  `webhooks rotate-signing-secret` and `oauth-grants revoke` need
  `--confirm-destructive`. The flag is an invocation guard checked before any
  file, credential or network access, not authorization: a send still needs
  the operator's prior approval. `login`, `logout`, `auth *`, `doctor`,
  `open`, `docs`, `update`, `completion`, `careers *`, every `* open` and
  both `listen` commands are refused outright; `commands` runs without a
  credential and `whoami` is a read.
- **Environment and retention:** the vendor sees an allowlist (PATH, HOME,
  locale, TERM, TMPDIR, `MISE_*`) plus `DO_NOT_TRACK=1`,
  `RESEND_TELEMETRY_DISABLED=1`, `RESEND_NO_UPDATE_NOTIFIER=1`, `CI=1` and an
  isolated `XDG_CONFIG_HOME` (`~/.local/state/resend-cli/xdg`), so telemetry,
  the update check, interactive prompts and any `~/.config/resend` login
  cache are out of the path; `RESEND_BASE_URL`, `RESEND_PROFILE`,
  `RESEND_CREDENTIAL_STORE`, `NODE_OPTIONS` and the rest of the parent
  environment never reach it. `RESEND_API_KEY` is set only for credentialed
  classes and only in the child. Nothing is retained: no key is written
  anywhere, and `--where` lists any vendor file that appears under the
  isolated config home so a regression is visible.
- **`--where`:** binding state (bound, unbound or invalid; project; record
  UUID), bws binary and token *presence* (env set or file exists; the file is
  never read), vendor pin
  convergence, the isolated config home, and which parent variables were
  ignored. No credential read, no network; `--version` and `--help` are
  likewise credential-free, and a help run forwards only the command path
  plus `--help` (a stray `-h` among send arguments cannot become a send).
- **Pin and install:** the wrapper refuses a vendor whose `package.json` is
  not 2.23.0 (`vendor_version_mismatch`) or that is absent (`vendor_missing`,
  naming the installer). `scripts/resend-cli-install.sh install`
  converges the prefix (idempotent; a broken prefix is set aside under
  `~/.local/lib/tool-backups/resend-cli`; one install at a time under an
  exclusive flock on `~/.local/lib/resend-cli/.install.lock`: a second run
  waits up to `RESEND_CLI_INSTALL_LOCK_WAIT` seconds, default 600, then
  rechecks convergence under the lock, or fails typed on timeout) and
  `check` reports it without taking the lock. It runs on
  demand rather than from `./setup`: the install-smoke image
  has no pnpm and the hermetic sync smoke must not reach npm. Bumping the
  pin: update `PIN_VERSION` and `VENDOR_PIN`, regenerate
  `tests/fixtures/resend-cli/commands-<pin>.json` from `resend
  commands`, classify any new leaf, and list any new send-capable option in
  `SEND_OPTIONS` (the fixture carries option flags; the suite fails on a
  `--send` option the map does not escalate).
- **Permissions:** the three `--confirm-*` forms are `ask` rules for the
  bare `resend-cli` shim, for any spelling that ends in it
  (`Bash(*resend-cli *--confirm-send*)`: the `~/.local/bin` link, an
  absolute path, `bash …/resend-cli`, `env`/`timeout` wrappers, a leading
  assignment, a `cd … &&` chain) and for any interpreter running the module
  (`Bash(*resend_cli.py *--confirm-send*)`; a bare `python3 …` shape would
  otherwise fall under the `Bash(python3:*)` allow rule). `defaultMode` here
  is `bypassPermissions`, so these rules are the only prompt in front of a
  send. Live probe, 2026-10-12, Claude Code 2.1.296, same method as the
  2026-10-07 probe below (`claude -p --setting-sources ""` with only this
  permissions block, a stub `resend-cli` and `resend_cli.py` that only log,
  one shape per run, the stub's log as the evidence): the bare shim, the
  absolute path, `env resend-cli`, `cd /tmp && resend-cli …`,
  `~/.venv/bin/python3 …/resend_cli.py` (which an allow rule also matches)
  and `/usr/bin/python3 …/resend_cli.py`, each with a confirm flag, were all
  denied under `default` and under `bypassPermissions`; the
  `python3 …/resend_cli.py emails list` control ran in both modes and the
  unmatched `<path>/resend-cli emails list` control ran only under bypass.
  No text rule covers a confirm flag spelled with quotes or escapes (the
  2026-10-07 probe), held in a variable (`flag=--confirm-send; resend-cli
  emails send "$flag"`) or hidden in a `bash -c` string: the wrapper still
  receives the expanded flag. That is why the registered WhatsApp shell guard
  also dispatches `hooks/PreToolUse/resend-write-guard.js` (pro-gate
  round 1 on dotfiles#1742): it asks, bypass mode included (there it refuses
  instead when the same command also writes a file), whenever a
  command runs `resend-cli` / `resend_cli.py` / `python -m resend_cli` with a
  path whose tier is send, write or destructive (a mirror of the wrapper's
  `COMMANDS` map, cross-checked by its test; aliases such as `broadcasts rm`
  count) or a path it cannot read literally (a variable, a substitution, a
  glob or brace, a shell wrapper, `eval` of a held string, a here-string or
  heredoc fed to a shell, a process substitution). The decision is keyed on
  the command path, never on the flag text, so no spelling of the flag
  matters. Behind that structural reading sits a fail-closed text rule: from
  the first literal `resend-cli`/`resend_cli` in the command on, any send,
  write or destructive path asks unless it is an argv word of a simple command
  that provably carries a plain `help` first or a plain `-h`/`--help`,
  `--where` or `--version` (the wrapper runs nothing then). Provably means a
  small reading of the whole text as bash splits it (quotes, escapes,
  comments, heredoc bodies; only space, tab and newline separate words): the
  CLI is that command's command word, or the script of `bash`/`sh` or a
  python script or `-m` module, after any assignments; the flag is an
  unquoted whole word before any word bash may turn into `--` (an unquoted
  expansion or substitution, `"$BODY"` with no other text, `$@`, a brace or
  bracket set, a glob such as `-*`), and a process substitution glued to it
  (`-h<(true)`, which bash hands over as `-h/dev/fd/63`) makes it no flag;
  and the path itself is a word of that command whose value is certain, so
  a substitution inside a help call still asks. Help-like text in an operand (`--text "see --help here"`), a comment,
  a redirection target, `bash -c`'s `$0`, a substitution's output and an
  argument of another program (`echo`, `printf`, `xargs`, `env`) never
  exempt (Codex review on 0816d57b and its changed-hunk reviews). Over-asks
  kept on purpose: a quoted flag (`"--help"`), help after `"$BODY"`, an
  unquoted expansion in the CLI path (`$HOME/.local/bin/resend-cli`; quote
  it or use `~`), and help run through any other launcher or option
  (`command`, `exec`, `nohup`, `sudo`, `timeout`, `time -p`, `bash -x`,
  `npx`); run help as `resend-cli … --help`. The round-1 refute fleet showed why: a bash comment, `$'...'` escape or
  heredoc body holding an apostrophe desyncs the shared lexer (dotfiles#1748),
  and `$'resend-cli'`, `{resend-cli,}`, `echo '…' | setsid sh`, a
  printf-built line, `python3 -m runpy resend_cli`, `uv run python -m
  resend_cli` or `python3 $(echo …/resend_cli.py)` leave it no named
  executable, while the text still spells the write. The cost is that data
  which spells a write (`rg 'resend-cli emails send' docs/`, a commit message
  quoting one) asks too; keep such mentions to the read verbs. It passes
  reads, `--where`/`--version`/help, bare and group
  calls, refused and unlisted paths, file operations, searches, git and commit
  messages that only name the CLI; if the classifier cannot load, the
  registered guard asks on any named `resend-cli` command path at all. A
  command over 32 KiB that names the CLI asks unread: some of these readings
  are quadratic, and a hook killed at its 5 s timeout passes. The registered
  `whatsapp-guard.js` keeps its established posture past its 1 MB stdin cap
  (input it cannot parse passes), so no floor reads a Bash command that long;
  one tool call is not expected to carry one. A name
  that never appears literally (`r=resend; ${r}-cli`, `resend-c*`,
  `resend_c*.py`, a module name held in a variable) is outside any text
  classifier and is the open decision in dotfiles#1749; renamed copies,
  `python -c`, a script read from stdin and the vendor binary run outside the
  wrapper are outside that boundary too. There is no prompt-free grant for any
  `resend-cli` form yet, so named reads prompt in normal mode. Allow rules for
  the read verbs are the operator's call, proposed in dotfiles#1741's PR.
- **Seams:** `RESEND_CLI_VENDOR_PREFIX`, `RESEND_CLI_BINDINGS_FILE`,
  `RESEND_CLI_STATE_DIR`, `BWS_TOKEN_FILE` and `RESEND_CLI_BWS_TIMEOUT` are
  test seams the wrapper honors in production too; `--where` lists any that
  are set as `seam_overrides` (names only). They are not a boundary: a
  caller who can set them already controls `PATH`, which is where `bws` is
  found, and can read the token file directly.
- **Acceptance boundary:** `tests/test_resend_cli.py` is fixture-only
  (fake bws, fake vendor, fixture bindings) plus a credential-free run of the
  real pinned vendor where it is installed. The live authenticated read is a
  separate acceptance step: one `resend-cli emails get` of a known delivered
  PRBot email through the real wrapper and the bound MAIN record, checking
  only the returned id and status (2026-10-13 on dotfiles#1742).

## Stripe, PostHog, Supabase and Vercel: read/write admin through CLIs

Operator direction 2026-10-07 (dotfiles#1658): agents get read/write admin access
here, not the read-only vendor MCP servers. Each tool below covers at least what
its MCP server did. The destructive or money-moving forms carry an `ask` rule in
`settings.json`; everything else is allowed.

What is enforced and what is not: the CLIs refuse a gated write unless its
confirm flag is present, before any credential read. The operator prompt on
top of that is cooperative. Claude Code matches rules against the raw command
text. A probe on 2026-10-07 (Claude Code 2.1.292, renamed stub commands, the
rules of dotfiles#1661) showed every plainly spelled ask form prompting and
every listed allow form running. But `--confirm-"money"`, `--confirm-mon''ey`
and `--confirm-m\oney` ran without a prompt while the CLI still received
`--confirm-money`, and so did `python3 bin/stripe_api.py ...` through
the pre-existing `Bash(python3:*)` allow. A flag held in a variable or a raw
API call with the key goes around the rules the same way. Agents spell
confirm flags plainly and call the installed command, never the module.

**`stripe-api ACCOUNT METHOD PATH`** (ACCOUNT is a name from the account map, `stripe-accounts.json`) calls the
Stripe REST API directly with that account's restricted live key. Whatever the
key grants is reachable. A 403 means the key lacks that resource; grant it in
the dashboard rather than switching keys.

```bash
stripe-api acme GET /v1/subscriptions -d status=active -d limit=100 --paginate
stripe-api acme_shop GET /v1/customers/search -d "query=email:'a@example.com'"
stripe-api acme_shop POST /v1/webhook_endpoints/we_123 -d 'enabled_events[]=invoice.paid'
```

- Keys resolve env `STRIPE_RK_<ACCOUNT>`, then BWS (same
  names, seeded 2026-10-07 from the keys the `stripe-*` MCP servers used), then
  `~/.secrets`. `--where` reports presence only. A failed BWS read (retried
  once) is `credential_unavailable`: retry later, never re-seed. Only
  `credential_missing` means BWS answered without the key. On 2026-10-07 a
  transient BWS failure surfaced as "missing" before this split.
- `-d` pairs are query parameters on GET, form fields on `/v1` writes (Stripe's
  bracket syntax: `metadata[k]=v`, `expand[]=customer`), and a flat JSON object
  on `/v2` writes; `--json-body FILE|-` sends nested JSON to `/v2`, and most `/v2`
  endpoints also need `--stripe-version`.
- Every POST carries an `Idempotency-Key` that the invocation's own retries
  (429, 5xx, `Stripe-Should-Retry`) reuse. If the outcome is uncertain, the
  error prints the key. Re-run with `--idempotency-key <it>` and Stripe replays
  the first result instead of charging twice.
- Writes are fail-closed. A POST runs unprompted only when its path is on the
  `CONFIG_WRITES` list in `bin/stripe_api.py`: webhook endpoints,
  products and product features, prices, customers and customer tax ids, tax
  and shipping rates, billing portal and payment method configurations,
  payment method domains, files and file links, radar value lists, entitlement
  features, report runs, quotes before acceptance, checkout session expiry and
  `/v2` event destinations. Every other POST refuses without
  `--confirm-money`. Known money-moving paths are checked first, so a path on
  both lists still refuses: refunds, payouts, transfers, charges, payment
  intents, subscriptions (including the legacy
  `/v1/customers/{id}/subscriptions` route), invoices, credit notes, coupons,
  promotion codes, customer balances, disputes, top-ups, issuing, treasury,
  checkout session creation, payment links, connected and legacy account
  writes including payout destinations, customer sources, cards and bank
  accounts, application fee refunds, quote acceptance, tax, terminal,
  `/v1/billing` usage and credit grants, climate orders, card forwarding,
  balance settings, and `/v2` money management, billing and payments. A
  customer create or update that sets `balance`, `cash_balance`, `coupon`,
  `promotion_code` or `discounts` also refuses. Anything else (account links,
  setup intents, identity, test helpers, `/v2/core/accounts`, a new endpoint)
  refuses as unlisted: add it to `CONFIG_WRITES` when a consumer needs it
  unprompted. Every DELETE refuses without `--confirm-delete`. Both refusals
  happen before any key read. Both flags carry an ask rule, so the operator
  approves each such call, and the parser refuses abbreviations: argparse
  would otherwise accept `--confirm-mo` for `--confirm-money` while the ask
  rule, a substring match on the full flag, missed it. The standing ruling is
  unchanged: a money-moving write needs a per-action go; a configuration write
  does not, but always gets an API readback. Under it, a customer update that
  sets a payment source or default payment method (`source`,
  `default_source`, `invoice_settings[default_payment_method]`), price
  creation and updates, quote finalize and cancel, and checkout session expiry
  run as configuration writes; turning any of them into a money gate is one
  entry in `MONEY_PARAM` or `MONEY_PATTERNS`.
- Every refusal, a malformed or unknown argument included, prints the JSON
  error envelope (`{"ok": false, "error": {"code": "usage", ...}}`) on stdout
  and exits 2. A response cut off mid-body (`IncompleteRead`) is an uncertain
  outcome like a timeout: a write's error names its idempotency key.
- `stripe_analytics`-style revenue summaries have no single REST endpoint;
  compute them from `GET /v1/subscriptions --paginate` and
  `GET /v1/balance_transactions --paginate`.

**`posthog-api PROJECT ...`** (PROJECT is a numeric id or an alias from the project map) runs `posthog-cli api ...` against that
project. The command surface is `posthog-cli api --agent-help`, which is the
same tool set as the PostHog MCP `exec` tool. Use the wrapper rather than
`posthog-cli api` with env variables. posthog-cli 0.8.2 replaces a
project-only override with the login's server-side active team
unless an organization id is also set, and the unprefixed
`POSTHOG_PROJECT_ID` outranks `POSTHOG_CLI_PROJECT_ID`. The wrapper sets both
organization and project in every name the CLI reads. An allow rule also does
not match past a `VAR=value` prefix, so the env form prompts in every session.
`--dotenv-file` did not carry the override in testing. Destructive tools
refuse without posthog-cli's own `--confirm`, which carries an ask rule. Bare
`posthog-cli api` is allowed only for `--agent-help` and `skill ...`, the two
forms the posthog-cli skill runs; any other bare call prompts, since it would
answer from the wrong project.

```bash
posthog-api "$PROJECT" call --json execute-sql '{"query":"SELECT count() FROM events WHERE timestamp > now() - INTERVAL 1 DAY"}'
posthog-api "$PROJECT" search insight
```

**`supabase-api COMMAND ...`** calls the Supabase Management API with the
personal access token. PROJECT is an alias from the project map or a 20-letter ref. It covers what the
read-only Supabase MCP (`@supabase/mcp-server-supabase --read-only` in the members app
and another private project) did and the writes it refused: `sql` (read-only endpoint
by default, `--write` for the read/write one), `logs` (the MCP's per-service
queries or raw ClickHouse SQL), `advisors`, `migrations`, `projects`, and
`api METHOD PATH` for every operation in the
[Management API](https://api.supabase.com/api/v1-json) (169 on 2026-10-07).
The vendor `supabase` CLI stays the tool for local development; installed
2.84.2 has no remote logs command, and its `db query`, `db advisors` and
`migration list` need `supabase link` state or a database password.

```bash
supabase-api sql "$PROJECT" 'select count(*) from public.users'
supabase-api logs "$PROJECT" --service postgres --since 6h
supabase-api advisors "$PROJECT" security
supabase-api api GET /v1/projects/{ref}/config/auth --project "$PROJECT"
```

- The token resolves env `SUPABASE_ACCESS_TOKEN`, then the bws record of
  that name (seeded 2026-10-19 with the token minted that day, read through
  `bws secret list` like the Stripe keys), then the named line in
  `~/.secrets`, parsed and never sourced; `--where` reports presence only.
  A failed bws read (retried once) with no `~/.secrets` line is
  `credential_unavailable`: retry later, never re-seed. Only
  `credential_missing` means bws answered without the record. An env token
  that Supabase rejects with 401 is retried once with a different bws or
  `~/.secrets` token, and the result then carries `stale_env: true`: the
  shell outlived a rotation and still exports the revoked token. The
  `supabase` CLI and the migration scripts (`migration-apply.sh`, through
  `scripts/lib/supabase-access-token.sh`) take the same env → bws →
  `~/.secrets` order but never retry, so run them with
  `env -u SUPABASE_ACCESS_TOKEN` from such a shell.
- The `supabase` CLI picks its output format from its environment: v2.122.0
  prints one-line JSON when `CLAUDECODE` or `AI_AGENT` is set, and otherwise
  a table whose cells are wrapped in backticks. A script that parses its
  output must pin the format (`--output-format json`; `-o json` still prints
  the table) or it reads one shape under an agent and another under systemd.
  In JSON mode a failure is JSON on stdout too
  (`{"_tag":"Error","error":{"code":…,"message":…}}`, exit 1, stderr empty or
  progress text only), so read the reason from stdout, not stderr.
  Output and errors redact `sbp_` tokens, `sb_secret_` keys, every JWT whose
  role is not `anon`, and string values under secret-named keys (`smtp_pass`,
  `jwt_secret`, `*_secret`, passwords, tokens, `*_api_key`, `*_access_key`,
  the pgsodium `root_key`, `private_jwk`), except anon and publishable keys.
  A provider message that echoes a secret-named value the request sent, in
  its body or `--query`, is masked too. A
  redacted value is a placeholder: a write whose body or query carries one
  exits 2 before any token read, so omit that field from the body instead.
  The project secrets endpoints (`/v1/projects/{ref}/secrets`) carry each
  credential under the neutral key `value`, which the spec types as a plain
  string, so there `value` is redacted in responses and masked when echoed,
  and only `name` and `updated_at` stay readable.
- `logs` needs a window of at most 24 hours (`--since 6h`, or `--start` and
  `--end` in UTC ending in `Z`). Without one the endpoint answers HTTP 200
  with an `error` body; the CLI checks the window first and exits 1 on such a
  body, after retrying one that asks for a retry.
- Writes are fail-closed. GET and three read-only POSTs
  (`database/query/read-only`, `network-bans/retrieve[/enriched]`,
  `vanity-subdomain/check-availability`) run unprompted and retry on 429 and
  5xx. The listed configuration writes run unprompted and are never retried:
  project rename (`PATCH /v1/projects/{ref}`), action run status, backup
  schedule, restore point, database webhooks enable, and custom hostname
  initialize and reverify. Every other non-GET (SQL writes, migrations,
  restores, branch writes, deletes, pause, restart and upgrade, keys,
  secrets, auth, network and SSL config, function deploys, spend, and any
  endpoint not listed) refuses before any token read unless given
  `--confirm-destructive`, which carries an ask rule; abbreviations are
  refused. A branch ref can be the production project, so branch writes are
  gated too. A write that fails uncertainly, a body cut off mid-read
  included, says to GET the resource before repeating it. After a
  configuration write, GET it back yourself. Every refusal, a malformed or
  unknown argument included, prints the JSON error envelope and exits 2.
- `sql` without `--write` opens with `set transaction read only`. The endpoint
  runs as `supabase_read_only_user`, and most projects set
  `default_transaction_read_only` on that role; an older one can lack it. On one
  such project (2026-12-22) the read route accepted an `UPDATE` on a `pg_net`
  table, and the role could call a `security definer` function that writes. With
  `--param` the API takes one statement, so there the project's own setting decides.
- Verified read-only on 2026-10-07: project listing, advisors, migrations and
  bounded logs returned data; a `select 1` SQL query answered from the
  read-only endpoint. One `create table` probe was sent to
  that endpoint without prior clearance; it was refused (42501, permission
  denied) and `to_regclass` confirmed nothing was created. No other write
  statement was sent.

**`vercel`** is allowed in full, including `vercel api PATH` (`--paginate`).
Ask rules cover deletes (`rm`/`remove`/`del` at any depth, `vercel api` with
`DELETE`); production changes (`--prod` and its long form `--target
production`, `redeploy`, `alias`, `rr`/`rolling-release`, `promote`,
`rollback`); spending (`buy`, `domains buy|move|transfer-in`,
`integration add|accept-terms|update`); `disconnect` at any depth; `logout`;
`--dangerously-skip-permissions`; Blob store deletion (`blob delete-store`,
`blob empty-store`) and `cache dangerously-delete`; removing deployment
protection (`project protection disable`, either spelling of `project`);
`mcp`, which writes MCP client configuration; `login`; and every `vercel api`
call that is not a plain GET. `vercel api` defaults to GET but switches to
POST when `-F`, `-f` or `--input` supplies a body, so `-X`, `--method`, `-F`, `-f` and `--input`
each ask; no path glob can separate a production promote or a purchase from a
harmless write, and the named subcommands cover admin writes. vercel rejects
abbreviated options (`--deb` is "unknown or unexpected option"), so these
substring rules have no abbreviation gap. `redeploy` asks in every form because
its help does not say which target it keeps, and `alias` asks for `ls` too
because `set` is its default subcommand. vercel also confirms a delete
interactively unless `rm` gets `-y/--yes` or `vercel api` gets
`--dangerously-skip-permissions` (`--help`, CLI 51.2.1 as installed
2026-10-07); a headless agent cannot answer that prompt. Collectors never
issue a delete or any command above, and an approved delete passes the skip
flag. Those subcommand rules match only when the subcommand directly follows
`vercel`, and vercel accepts global options (`--cwd`, `--scope`, `--debug`,
`--token`) before it, so `vercel --scope x rm app` would match none of them.
`Bash(vercel -*)` therefore asks on any leading flag; agents put global
options after the subcommand (`vercel ls prbot --scope <team>`), where every
subcommand's help lists them.

Allowed by design, under the configuration-write ruling, with a readback
afterwards: environment variable writes in any environment, production
included (`env add|update NAME production`; pass the value on stdin, never
with `--value`, which puts it in the transcript); `domains add`;
`dns add|import`; and `cache purge|invalidate`. `env pull` and `env run` read
secrets, and secret reads stay a convention rather than a gate, as for
`~/.secrets`; `env run` executes nothing a Bash call could not.

## vast.ai GPU rental: `vastai` and `vast-ssh`

`vastai` (`bin/vastai`, a shim to `vastai_wrap.py`) wraps the vendor CLI
(PyPI `vastai==1.8.3`, pinned in a uv venv at `~/.local/share/vastai-cli/venv`)
so agents can search offers, rent a GPU instance, work on it over ssh, watch it
and destroy it. The vet behind every rule here:
`docs/vets/2026-10-13-vastai-cli-harness-vet.md`.

**This spends real money.** The account has auto top-up enabled and the vendor has no spend cap or TTL
flag, so the prepaid balance is not a ceiling. The rate is: vast looks at the credit about every 15
minutes (84 of 86 refills of 2026-12-26 and -27 came at 1, 16, 31 or 46 past) and adds
`autobill_amount` when it is under `autobill_threshold`, so refills carry four times the smaller
of the two an hour, $40 at $10 and $10. Past that the credit reaches zero and every instance on
the account stops, as happened four times on 2026-12-25 and -26. `compute-pool ls` prints the
room left (90% of that rate and a day's share of the credit, less what runs), and a set waits for
room before it buys or restarts a machine. Label every instance with the
job or issue it serves, destroy it when done, and audit with
`vastai show instances --raw` before and after. `actual_status` says nothing
about the job: a box whose trainer had died stayed `running` and billing for
about 2.4 hours (~$10) because its keeper watched instance status only. An
unattended keeper has to read the job's own output and destroy on job exit or
stall.

| Step | Command |
|---|---|
| Find an offer | `fleet` for our own machines, then `compute-pool prices --gpu RTX4090` or `--cores 64` (on-demand and bids over six merged searches; "Compute venues" below). For a filter those lack: `vastai search offers --raw --limit 10 -o dph_total 'gpu_name=RTX_4090 num_gpus=1 verified=true rentable=true'`, then pick an `id`. `-o dph_total` sorts by hourly price. Any GPU class, count or price is the agent's call; nothing here caps it. Optional query fields (from `search offers --help`): `dph<2` (an hourly price ceiling, if the job wants one), `num_gpus>=2`, `gpu_ram>=24` (GB per GPU), `cuda_vers>=12.4`, `inet_down>=500` (Mb/s), `reliability>0.98`, `disk_space>=100` (GB), `geolocation=US` or `geolocation in [US,CA]` (two-letter codes). Results carry `dph_total` and `reliability2`; those are result fields, not query fields. `-i`/`--type bid` prices interruptible offers. The `--raw` result is a top-level array; `\| jq -r '.[] \| [.id,.gpu_name,.dph_total,.inet_down,.reliability2,.geolocation] \| @tsv'` prints one line per offer. |
| Rent | `vastai create instance <offer-id> --image <docker-image> --disk 40 --ssh --direct --label '<label>' --cancel-unavail --raw`, with the `<label>` that `compute-pool stamp --owner <campaign> --ttl 3h --venue vast` prints (`owner=<owner>;expires=<unix>;.s-<session>`; a free-text label reads `UNLABELLED` to `compute-pool`, so `sweep` never removes it), answers `{"new_contract": <instance-id>, "success": true, "instance_api_key": "[redacted by the vastai wrapper]"}`: the vendor prints that per-instance credential in clear (observed live), and the wrapper redacts every `*api_key` string field on both streams, so create output is safe to quote. It redacts `jupyter_token` the same way, which `show instance(s) --raw` otherwise prints in clear for every instance (seen live on 2026-10-14). `--onstart-cmd '<shell>'` runs at boot; `--env '-e KEY=VAL -p 8080:8080'` sets env and port mappings; `--bid_price <$/h>` makes the instance interruptible (see the Interruptible row). Without `--cancel-unavail` a failed schedule leaves a stopped, storage-billed instance behind. Offer ids churn: a host is relisted under a new id within seconds, and `create instance` on an id from an earlier search answers `no_such_ask` (the wrapper exits 1; seen twice in the first live run). Search and create in one script, and on `no_such_ask` re-search and take the new top row instead of reusing the old id. |
| Wait for boot | poll `vastai show instance <id> --raw` until `.actual_status == "running"` (about 3.5 minutes observed for an 8x RTX 4090 with a 10 GB devel image; `actual_status` is null for the first seconds, then `loading` while `status_msg` shows the image pull). A slow-link host can sit in `loading` far longer (observed: 26 minutes before it was destroyed, with avoidable cost carried into the job's total); `inet_down>=500` in the query filters those hosts out, and a box still loading long after the image should have pulled is cheaper destroyed than waited out. While loading, `ssh-url` hands back the proxy endpoint and it answers `Connection refused`: the same not-ready state as a connect timeout. One status line with the cost so far, exit 1 once the instance is gone: `vastai show instance <id> --raw \| jq -e 'if .id then {id,label,actual_status,status_msg,dph_total,duration,num_gpus,cost_so_far:((.dph_total//0)*(.duration//0)/3600)} else null end'` (`duration` is seconds since start; the formula matched the bill in the first live run). |
| Shell, run | `vast-ssh <id> -- nvidia-smi -L` runs one command; `vast-ssh <id>` opens a shell. A connect timeout or `Connection refused` while booting is normal: poll and retry. With `--direct` the endpoint is the host's own IP and port, not the `ssh_host`/`ssh_port` proxy that `show instance` reports. `vast-ssh` passes `LogLevel=ERROR`, so the known-hosts notice and vast.ai's login banner that the first contact with a box used to put on stderr (three lines, observed; a second contact prints neither) are gone, and stderr carries only errors: never filter it, a `2>&1 \| grep -v …` pipe replaces ssh's exit status with grep's (the first live run did that on about 30 calls after seeing the banner once in a wait script's log). Piping a file in with `vast-ssh <id> -- 'cat > path'` works (36 MB observed, checksum matched). The vendor's `execute` is broken in 1.8.3; use ssh. |
| Logs | `vastai logs <id> --tail 200 --raw` (`--filter <grep>`; `--daemon-logs` for the host daemon). |
| Audit | `vastai show instances --raw` lists every instance (`id`, `label`, `actual_status`, `gpu_name`, `dph_total`); `-s running` filters. `compute-pool ls --venue vast` lists the same instances with owner, expiry, renting session and whether each is idle now. |
| Interruptible | Same steps with a bid: `search offers --type bid` (alias `-i`) lists offers whose `min_bid` is the machine's interruptible floor. On 2026-12-05 the cheapest verified interruptible floor per GPU ran 0.36 to 0.58 of the cheapest on-demand floor per GPU (H200 0.36, H100 SXM 0.38, RTX 4090 and 5090 0.52, B200 0.58), steady over 48 minutes of polling. `create instance <offer-id> ... --bid_price <$/h>` bids for the whole machine, as its help text says; the "Per gpu bid price changed" message `change bid` prints is wrong. On a 2x RTX 4090 whose search row said `min_bid` 0.418 (the machine's floor, beside its on-demand `dph_total` of 0.420), a 0.627 bid put `dph_base` at 0.627 and the bill read "0.110 hours at $0.627/hour" for the instance, wall-clock hours, so the winner pays its own bid, not the floor. Compare per GPU by dividing by `num_gpus`. Bid above the floor: dstack and SkyPilot bid exactly `min_bid`, and dstack#4516 reports a 4x B200 outbid about 10 minutes in. Once created, the instance's `min_bid` field showed 0.157, not the search row's 0.418, so read the floor from the search. When outbid (forced live with `change bid <id> --price <low>`), the instance went to `exited` within 45 seconds with no notice, processes killed. After a winning `change bid`, it was `running` again about 110 seconds later with its disk intact, and `--onstart-cmd` had run a second time. Storage bills while it waits. A restartable job therefore writes checkpoints to the instance disk and resumes from them in its onstart command. A timed scorer or anything that must not stop stays on-demand. |
| Stop, resume | `vastai stop instance <id>` (storage still bills), `vastai start instance <id>`. |
| Destroy | `vastai destroy instance <id> -y`, then confirm with `vastai show instance <id> --raw`, which answers `{"instances": null}` for an id the account no longer owns (observed live for an unowned id; the first real destroy should be watched end to end). `vastai destroy instances -y <id> <id>…` for several. |
| Account | `vastai show user --raw \| jq '{id, credit, balance, balance_threshold_enabled}'`; never paste the whole object, it echoes `crisp_hmac` and `sid`. `vastai show invoices-v1 --raw` for charges. |
| SSH keys | `vastai show ssh-keys --raw`; `vastai attach ssh <id> "<pubkey>"` adds a key to one running instance. Registering a new account-wide key needs `user_write`, which the agent key lacks: use the console. |

Rules that bite on the first call:

- **Pass `--raw` to everything you parse.** Without it the wrapper adds
  `--full` (and `--no-color` when stdout is not a terminal) because the vendor
  pages long output through `less` with no TTY check; tables are for humans.
- **Check the exit status, then the field.** The vendor exits 0 after API
  errors; the wrapper exits 1 when the vendor's stderr carried
  `Failed with error NNN` or a `--raw` `{"error": true, "status_code": N,
  "msg": …}` object, relaying that stderr. A `show instance <bad-id> --raw`
  still answers `{"instances": null}` with exit 0, so test the field.
- **Credential:** env `VAST_API_KEY` → bws `VAST_API_KEY` → `~/.secrets`.
  `vastai --where` names the source and never the value. Exit 4: nothing
  found (seed with the account's secrets helper).
  Exit 5: bws failed, hung or stayed rate limited (retry, never re-seed). Exit
  3: venv missing, the two recreate commands were printed. Exit 2: refused,
  reason on stderr.
- **bws rate limit.** bws answers a burst of parallel calls on one token with
  `429 Too Many Requests` ("Slow down! … Try again in 1s"). Measured
  2026-12-05: 18 of 24 parallel `bws secret list` calls refused, 0 of 24
  parallel `bws secret get` calls. That day twelve `vastai` calls from parallel
  campaign agents ended in exit 5 after two attempts 2 s apart. The wrapper now
  retries a 429 with jittered exponential backoff (six calls, about 23 s of
  waiting on average and 35 s at most) and says "rate limited (429)" when it
  gives up; other bws failures are
  retried once, as before. Its exit-5 message is its own classification and
  never relays bws's stderr.
- **Exact-record binding (optional).** With `vastai-bws-bindings.json` in the
  overlay (or `VASTAI_BWS_BINDINGS_FILE`; shape in
  `config/vastai-bws-bindings.example.json`) the wrapper reads the key with
  one `bws secret get <id>`, checks the record's id, key and project, and
  never lists the project, which reads every value in it. A bound get that
  stays rate limited or hangs is exit 5 with no list; any other bound-get
  failure, or a file that does not bind `VAST_API_KEY`, warns naming the file
  and lists the project instead.
- **Refused by the wrapper:** `set api-key` (plaintext key file), `--api-key`
  (key in argv), `--explain` and `--curl` (both print the full key), a
  non-loopback `--url` or `VAST_URL` (sends the key to that host), `update`
  (self-update outside the venv), and `destroy instance(s)` without `-y`
  (headless, the vendor prints `Aborted.` and exits 0 while billing continues).
  The flag guards read argparse prefix abbreviations the way the vendor does,
  so `--cur`, `--expl`, `--ur` and `--api` are refused too; spell flags out.
- **Key scope** (`agent-wsl-host`): user read, instances read and write, billing
  read, misc (offer search). No user write (cannot mint keys or account ssh
  keys), no billing write (cannot move credit). Every write it can do is an
  instance operation; the blast radius is instances and what they cost.
- **Sandboxes need a VM offer.** A standard instance is a Docker container
  with no user namespaces and no systemd, so `bwrap`, `unshare -U` and
  `systemd-run --user` fail there. Search with `vms_enabled=True` and rent the
  vendor's KVM image by its fully qualified name, `--image
  docker.io/vastai/kvm:ubuntu_terminal`. Campaign observations, not vendor
  guarantees: a campaign status line from 2026-11-26 records vast running the
  kvm image as a plain container until the name was fully qualified (two
  instances destroyed first). On 2026-12-05 one VM took 3-6 minutes after
  `actual_status` read `running` before `vast-ssh <id> -- true` answered, so
  keep polling through the connection refusals; Ubuntu 22.04's bubblewrap
  0.6.1 lacks `--size`, so that campaign built 0.10.0 from source; and the VM
  (30 vCPU, about $0.37/h with a 100 GB disk) ran a real `bwrap --unshare-all`
  sandbox under a systemd user scope for scored jobs.
- **`ssh-url`** ignores `--raw`, prints `ssh://root@HOST:PORT`, and can cache a
  `-1` port if asked before the instance has one. `vast-ssh` accepts only a
  proper URL line and keeps a per-instance known_hosts file under
  `~/.ssh/known_hosts.vastai/`, because vast.ai proxies reuse host:port across
  instances and one shared file would false-alarm.
- **Long jobs over `vast-ssh`:** launch them detached from a script on the
  instance: pipe it in with `vast-ssh <id> -- 'cat > launch.sh'`, where the
  script's line is `nohup setsid bash run.sh > run.out 2>&1 < /dev/null &`,
  then `vast-ssh <id> -- bash launch.sh` and poll `run.out` with later calls.
  The inline form `vast-ssh <id> -- 'cd dir && nohup setsid bash run.sh >
  run.out 2>&1 < /dev/null & echo launched'` is not detached: the `&`
  backgrounds the whole `cd && nohup …` list as a subshell whose own stdout
  and stderr are still the ssh session, so the call lasts as long as the job
  (measured: 27 s for a 25 s sleep; in the first live run a setup launched
  this way held its call 43 s and two trainer launches held theirs past the
  Bash tool's default 300 s foreground timeout, after which the tool moves
  the call to the background without killing it). Group the launch instead, `cd dir && {
  nohup setsid bash run.sh >> run.out 2>&1 < /dev/null & }; echo launched`,
  which returned in 1 s with the job alive, or keep it in the shipped script.
  A remote `>` inside the quoted string also trips dcg's truncating-redirect
  rules (`redirect-truncate-root-home`, `redirect-truncate-dynamic-path`),
  which read it as a local redirect: use `>>`, or put the redirect in the
  script. The same script pattern is how a worktree session gets a loop onto
  the instance: its command-shape guard refuses a quoted compound command
  after `--`, such as `vast-ssh <id> -- 'timeout N bash -c "until …; done"'`
  (refused and papercut-logged the same day); `bash poll.sh` passes.
- **Interactive-only vendor paths:** `show invoices-v1 --charges` prompts even
  with `--full` (use `--raw`); `cloud copy --schedule` cannot be made headless.
- Every vendor process, `--version` included, fetches the GPU-name catalog
  from the console at import and creates XDG config, cache and state
  directories; the wrapper points credential-free commands at a closed
  loopback port instead. The first authenticated call writes
  `~/.config/vastai/vast_role`. Update nudges are off
  (`VASTAI_NO_UPDATE_CHECK=1`).
- **The vendor's `SKILL.md`** (in the wheel, linked from `vastai --help`) is
  not installed: it says `curl | bash` and `set api-key`, and names two
  commands that do not exist (`update instance --bid_price`, really
  `change bid <id> --price`; `create api-key --permissions`, really
  `--permission_file`). This section is the instruction channel.
- **Other hosts and Codex** need the venv (the wrapper prints the two `uv`
  commands on exit 3), a bws machine token, and their own ssh key (console, or
  `attach ssh` per instance; `VAST_SSH_KEY=<path>`). Under Codex's read-only
  `$HOME`, spell calls as `XDG_CONFIG_HOME=/tmp/vast-xdg
  XDG_CACHE_HOME=/tmp/vast-xdg XDG_STATE_HOME=/tmp/vast-xdg vastai …`.
- **Native Windows shells** (Claude Code's Git Bash tool, PowerShell, cmd,
  Codex on Windows) get `vastai` and `vast-ssh` as hops into this wrapper, not
  a second install: `windows/bin/{vastai,vast-ssh}` (sh, for Git Bash) and
  their `.cmd` twins, deployed by `install_windows_copies` as real copies into
  `%USERPROFILE%\.local\bin` (`DOTFILES_COPIES` in `lib/manifest.sh`).
  Each runs
  `wsl.exe -e sh -c 'exec "$HOME/.local/bin/<name>" "$@"'`, so `$HOME`
  resolves inside WSL and no user name is spelled; the venv, the credential
  chain and every guard stay in WSL. The WSL shim puts `~/.local/bin` back on PATH because a
  non-login hop (or a systemd timer) arrives without it and `bws` lives there;
  before that fix the chain answered exit 5 "bws could not be read" from any
  non-login caller. The sh twins set `MSYS_NO_PATHCONV=1`, or Git Bash
  rewrites `/home/...` and any `/`-leading argument into `C:\Program
  Files\Git\...` paths. Nothing vast.ai is installed or stored on the Windows
  side: no vendor plugin (`vastai@claude-plugins-official`, which the vet
  skipped), no `pip install vastai`, no `set api-key`. A WSL session can
  exercise the hop: `cmd.exe /c %USERPROFILE%\.local\bin\vastai.cmd --where`
  and the sh twin under Git Bash (`"/mnt/c/Program Files/Git/bin/bash.exe" -c
  '~/.local/bin/vastai --where'`) both answered `bws:VAST_API_KEY` exit 0 on
  2026-10-22, a bogus subcommand passed the wrapper's exit 2 through, and an
  argv probe kept spaces, `=` and `/`-leading arguments intact. The fixed-path
  hop had passed the same --where probe on 2026-10-14 (an earlier session had
  seen vsock accept errors and this doc said re-entry was impossible; that was
  wrong). What such a probe proves is the shim and the wrapper under the
  operator's own token, never a sandboxed caller, which only a real Windows agent session
  can show. wsl.exe reports a launcher refusal as exit -1 (cmd
  `%errorlevel%`, PowerShell `$LASTEXITCODE`; Git Bash sees 127, a parent
  shell via `cmd /c` sees 255) while an inner exit is 0-255, so the `.cmd`
  twins branch on -1, print "WSL refused the hop" plus the whoami check on
  stderr, and `exit /b` with the original code; the sh twins add nothing
  because 127 is also a missing program or a remote `command not found`.
  The hop runs as whatever Windows account and token the caller holds, and
  WSL distributions are per user, so a sandboxed shell cannot reach the
  running distro. Codex's Windows sandbox answers `Access is denied. Error
  code: Wsl/Service/CreateInstance/E_ACCESSDENIED` (openai/codex#41415;
  confirmed 2026-10-14 from a Windows Codex session on this box, where
  `whoami` printed `<host>\codexsandboxoffline`: the `[windows] sandbox =
  "elevated"` service runs commands as `CodexSandboxOnline` or
  `CodexSandboxOffline`, and the Offline one means that chat also has no
  network); a hand-built restricted token of the same account dies in the
  client with "Not enough memory resources" instead. Either way the shell
  does not hold will's ordinary token: `whoami` names another account, or
  `whoami /groups | findstr /i "S-1-5-12 S-1-15-2"` lists a RESTRICTED or
  AppContainer SID (Codex's `unelevated` mode keeps will's name and restricts
  the token). The fix is to rerun outside the sandbox or with escalated
  permissions, never a vendor install. The agent cannot do that alone on
  this box: `C:\Users\user\.codex\config.toml` has `approval_policy =
  "never"`, so a sandboxed Codex chat never asks to escalate; the operator
  switches that chat to full access (the Codex app's permissions mode) or
  runs the command from WSL.
  Elevation is not the gate: the WSL service keys sessions by user SID and
  hands any same-user caller the running instance, a deny-only basic-user
  token (`runas /trustlevel:0x20000`) hops fine, and Claude Code on native
  Windows runs its shell commands unsandboxed.

## Nebius AI Cloud GPU rental: `nebius`

Nebius rents preemptible H100, H200, B200 and B300 GPUs (plus RTX PRO 6000 and
L40S) at spot prices, in 10 regions, each with its own default project. There
are two ways to rent:

- **Container job** (`nebius ai job`, "Serverless AI"): a stock image plus a
  command, the same shape as a vast.ai instance with an onstart script. There
  is no VM to manage.
- **VM** (`nebius compute instance`): a machine you ssh into.

Checked with CLI 0.12.315 on 2026-12-06.

**Install and sign-in are per host.** `./setup` does not install the CLI, so
check `command -v nebius` first. The official installer
(`https://artifacts.nebius.cloud/cli/install.sh`) edits shell rc files. To skip
that, fetch the binary it would fetch and put it on PATH yourself:
`https://artifacts.nebius.cloud/cli/release/<version>/<linux|darwin>/<x86_64|arm64>/nebius`.
`https://artifacts.nebius.cloud/cli/release/stable` names the current version.

Agents sign in as a service account, never as the operator:

- The CLI reads a service-account key only from a file
  (`profile create <name> --endpoint api.nebius.cloud
  --service-account-file-path <file> --parent-id <project>`).
- No environment variable sets the config path, so the profile goes in a
  config file of its own that every call passes with `-c`.
- Keep the key file mode 600 in a private directory under `/dev/shm`, and
  remove it when the work ends.
- A host that rents on Nebius names its sign-in helper in its own overlay
  rules.

**This spends real money with no hard stop.** The balance is prepaid, and
Nebius budgets only send email. Every rental therefore carries all three of
these:

1. A max-price pricing policy.
2. A `--timeout` or a timed delete.
3. A leftovers check after delete.

Never pass `--follows-spot-price`, which has no cap.

| Step | Command |
|---|---|
| Price | Keyless: `curl -s 'https://api.nebius.cloud/billing/v1alpha1/spot-price?pageSize=200'`. Each row has `productTitle`, `region` and `price.value` in $/GPU-hour. Prices differ sharply by region. On 2026-12-06 at 08:58 UTC: H100 0.79 in eu-north1; H200 0.79 in eu-north1, eu-north2 and us-central1, and 1.09 in eu-west1; B200 2.00 in us-central1 and 2.05 in me-west1; B300 1.00 in uk-south1, 2.60 in us-north1 and 14.70 in eu-west2. On-demand list prices on nebius.com/prices are several times higher (H100 4.50, B300 9.50). |
| Cap the price | `nebius billing pricing-policy create --parent-id <project> --name <job> --compute-instance-spec-v1-platform <platform> --pricing-max-price-v1-max-price <$/GPU-h, three decimals>`, then take `.metadata.id`. The platform names the GPU: `gpu-h100-sxm` for H100. The VM or job cannot bill above that price. |
| Container job | `nebius ai job create --parent-id <project> --name <job> --image <image> --gpu h100:1 --preemptible --spot-pricing-policy-id <policy> --timeout 20m --disk-size 100Gi --inject-file onstart.sh:/opt/onstart.sh --env K=V --container-command bash --args /opt/onstart.sh`, plus the `--labels` flag `compute-pool stamp` prints. Run it with `--dry-run` first, then with `--async`. `--async` prints no job id, so find it with `ai job list --parent-id <project> --filter 'metadata.name = "<job>"'`. `--spot-pricing-policy-id` requires `--preemptible` and cannot be combined with `--follows-spot-price` or `--on-demand`. `--cpu amd:N` replaces `--gpu` for a CPU-only job, but an account's CPU-only quota (`compute.instance.non-gpu.vcpu`) can be 0, and then `--dry-run` already answers `ResourceExhausted` (seen 2026-12-06). |
| Watch | `nebius --format json ai job get --id <id>`, then read `.status.state`. On the H100 run the job went PROVISIONING, STARTING, IMAGE_PULLING, COMPLETED. Create to container start took 4 min 9 s, most of it the pull of a stock PyTorch image; the script ran 3 s. That run saw no other terminal state. |
| Logs | `nebius ai job logs <id> --since 2h` (`--follow`, `--tail N`). Container output was there after the job ended. |
| Clean up a job | `nebius ai job delete --id <id>` took about 94 s. Then `nebius billing pricing-policy delete --id <policy>`: the job before the policy. |
| VM | A new project has no network: `nebius vpc network create-default --parent-id <project> --name default-network`. `--name` is required even though `--help` lists it as optional. Then `nebius compute instance create --async --parent-id <project> --name <job> --resources-platform <platform> --resources-preset <preset> --preemptible-on-preemption stop --recovery-policy fail --spot-pricing-policy-id <policy>` plus a managed boot disk (`--boot-disk-managed-disk-source-image-family-image-family ubuntu24.04-cuda13.0`), a network interface with a public IP, `--cloud-init-user-data` carrying your ssh key, and the `--labels` and `--boot-disk-managed-disk-labels` flags `compute-pool stamp` prints. The CLI default recovery policy `recover` is rejected for preemptible VMs. `--async` prints a bare operation id; look the VM up with `compute instance get-by-name`. It read STOPPED (reconciling), then STARTING, then RUNNING in 43 to 63 s. Delete took about 40 s. |
| Leftovers | Per project: `compute instance list`, `compute disk list`, `billing pricing-policy list`, `vpc allocation list` (public IPs) and `ai job list`, each with `--parent-id <project>`. An empty `ai job list` prints `{}`. |

Rules that bite:

- **A preempted VM stops; it is not deleted.** Its boot disk keeps billing
  until you delete the VM and the disk.
- **Quota.** Preemptible VMs count against
  `compute.instance.preemptible.count` (8 per region), not against the GPU
  quota. A 1x B300 VM ran in uk-south1 with B300 quota 0.
- **`--timeout` (5m to 168h, default 24h) is the only stop that survives a
  dead client, and it counts from create, not from container start.** On
  2026-12-06 a `--timeout 5m` H100 job created at 09:31:08 started its
  container at 09:33:17 and read `FAILED` with code `TimeoutExceeded` by
  09:36:16. At that moment its VM still read `RUNNING`, so delete the job and
  check leftovers anyway. Set the timeout to the provisioning time (2 to 4
  minutes) plus the run.
- **`--inject-file`** files are read-only in the container, at most 64 KiB
  each. A larger payload goes in the image, a `--volume`, or a download the
  script runs.
- **Interruptible prices across vendors are not like for like.** A vast.ai
  `min_bid` is a floor that a higher bid can take from you. A Nebius spot price
  is what the VM bills, up to your policy's cap.
- **Launchers add a risk here, not a guard.** SkyPilot 0.14.3 cannot use a key
  scoped to projects: `sky check nebius` lists the tenant's projects, answers
  `PERMISSION_DENIED`, and asks for editor on the whole tenant (run
  2026-12-06). Its Nebius spot VMs are created with `follows_spot_price`, the
  uncapped mode this guide rules out (its Nebius provisioner at v0.14.3).
  dstack 0.22.10 does set a max price, from its cached price list, but needs
  its own server. Rent with the `nebius` CLI.

## Compute venues, prices and leftovers: `compute-pool`

`compute-pool` rents machines, runs work on them and ends them: a set of machines on vast.ai or the
Azure credit (`up`, `each`), or one bounded job on Kaggle, Colab, Azure or vast (`run`). It also shows prices, credit
and what is billing. Anything else is rented with `vastai`, the host's Nebius helper, `az` run as the agents' Azure identity and
`modal` run as the agents' Modal token (each a host helper that takes `--exec CMD` like
the Nebius one). It reads the host's venue file (the
host's own amounts, dates and tool paths, kept in the overlay as
`compute-pool.json`; shape: `config/compute-pool.example.json`) and the wired
venues' own tools.

| Need | Command |
|---|---|
| Where can I rent, what credit is there, what is missing | `compute-pool status`: every venue with its state (`wired`: an agent can rent there today; `granted`: credit exists but a human step is missing; `applied`, `paid`, `off`), its tool, its credit and expiry (`USE SOON` at 14 days or fewer), allowed use and the missing human steps. Vast prepaid USD balance, what is left of Modal's monthly free credit (the venue's `monthly_credit_usd` less `modal billing summary`) and Colab compute-unit balance (`billing_surface: colab_compute_units`, never converted into USD) are read live, and an Azure credit entry with `since` (the day it began) has the subscription's cost since then taken off, and what running machines and uncollected jobs there may still use (read at most once an hour; the report runs up to a day behind, and when Azure turns a read away the last one stands for a day). It also says how long the credit lasts at the machines' hourly rate; every other figure prints with its as-of date and source. `--offline` skips live reads. |
| What one GPU costs now | `compute-pool prices --gpu H100` (families H100, H200, B200, A100, L40S, RTX4090, RTX5090, RTX PRO 6000, RTX 6000 Ada, G4, L4, T4; anything else goes to vast as one `gpu_name`, and when vast has none of that name it prints the nearest names vast does list). What is already paid for comes first: each venue with credit, the hours that credit buys (less the 5% of an Azure credit that `run` keeps back) and the command or tool that starts it, then the Colab shapes with reference CU/h rates (never mixed into USD) and runtime constraints, then the offers in cash. `--json` rows come in the same order, with `credit_hours`; a credit too small for one hour ranks with the cash. That order is from 2026-12-24, when a session read "Spend credit before cash" over a list sorted by price and rented the cheapest line, an H100 for cash. The 3 cheapest single-GPU offers per venue and tier (`--limit N`): vast on-demand (`dph_total`, verified, reliability above 0.98), vast interruptible (`min_bid`, the machine's floor), Nebius preemptible (the public spot price per GPU hour, disk extra), Azure Spot and on-demand (the public Retail Prices API's Linux list price for each whole-GPU size of the family, divided by its GPUs, disk extra; families also T4, A10, V100 and MI300X). Each Azure row names the vCPUs the size takes from quota (`--json`: `vcpus`, `usd_per_vm_hour`, and for Spot `max_price`, the VM price rounded up to the five decimals Azure takes, the lowest `--max-price` it accepts now): a Spot VM of any size draws on the region's one Spot pool (`lowPriorityCores`), an on-demand VM on its family's, and a pool smaller than the size cannot start it. The venue's `regions` list narrows Azure's single query per family; the API allows a handful of requests a minute (`x-ms-ratelimit-remaining-retailprices-requests` read 9 on 2026-12-08) and a 429 prints its retry-after. vast answers each search with a different subset of the matching machines (RTX 4090 on 2026-12-08: 55 per search, about 135 across six), so a single `vastai search offers` shows the cheapest of a sample and usually misses the floor (5 of 30 single searches over 15 minutes found the on-demand floor); `prices` merges six searches per tier, keeps one row per machine at its cheapest offer, and prints how many searches answered and how many machines they covered. It then prints how far the interruptible floor sits under on-demand (2026-12-08: RTX 4090 about 35 to 50%, H100 about 60%). An outbid instance stops with its disk kept and billing. Compare the actual bid per saved result, not just the hourly floor. Modal rows are the GPU alone, by the second, with CPU and memory billed beside it. A venue marked `cpu_only` prices no GPU VM; an Azure one with `gpu_jobs` still prices A100 and T4 jobs (tier `job`). Below them: credit at wired venues that lack this GPU, and at venues agents cannot use yet, with the missing step. Credit here means what can still pay for a GPU: expired and $0 entries are left out, and so is one the venue file marks `"gpu": false` (a hosted-model code). |
| What a run costs | Add `--duration 2h` to either `prices` command. This compares fixed runtimes, not equal performance. `--download-gb 50` adds one Vast download per machine before choosing the cheapest offers, even on the same host. An unknown transfer rate sorts last (`run_usd: null`). Other venues estimate compute alone: Azure VMs cost the whole VM, and an Azure job includes its startup allowance. `credit_covers_estimate` checks the amount and expiry on file, excluding bid floors and incomplete Modal quotes; only a live launch can confirm availability. Colab units stay separate. |
| What many CPU cores cost now | `compute-pool prices --cores 64 [--mem 100G] [--limit N]`: whole vast machines with at least that many threads, on-demand and bids, cheapest per thread-hour first plus the cheapest per hour when that is another machine. Each row names the cards that come with the machine. Unverified hosts are listed and marked `UNVERIFIED host`, since the largest CPU machines often are; a download price of half a cent per GB or more is shown (two H200 rentals of 2026-12-16 paid $2.26 and $2.17 for downloads). It names `fleet` first, the Colab shapes that have the cores, and what unspent credit covers: on Azure the cheapest size that fits in the venue's `cpu_regions` (up to 64 threads), on Modal one container (up to 128 threads), each with its hours left (`--json`: `free_credit_options`). Those two are for the credit only: past it a thread costs about seven times vast's (2026-12-24). Threads differ: EPYC 9xxx and Xeon Scalable have AVX-512, EPYC 7xxx does not. On 2026-12-24 a bid cost a median 0.80 of on-demand over 58 machines with 96 threads or more, a smaller saving than on GPUs, so a run that cannot resume loses little by going on-demand. A bid pays where the floor is far below that: on 2026-12-27 three machines with 128, 256 and 256 threads, bid 9 to 13% over floors of $0.20 to $0.35, ran a solver's batches of one to three minutes. In 51 minutes one was taken for good after 21, one stopped for two minutes after 29, one never stopped, and an hour of 256 busy threads cost $0.54 with all losses counted, against $0.92 to $1.60 on the same solver's three on-demand machines. Only those three offers were that cheap. With `--gpu CARD` as well, `prices` reads vast's verified hosts only and lists machines that have both the cards and the threads: the best for each number of cards, whatever `--limit` says, and what each on-demand one costs against as many cards and equally fast threads in rentals of their own. On 2026-12-27 four RTX 5090s with 128 threads were $1.878/h, and a GPU search and a CPU solver ran there side by side at full speed. |
| Run a list of independent commands | `compute-pool each NAME units.txt --gpu RTX_5090 --count 24 --kit ./kit --out runs -- ./search {}`; see "Compute sets" below |
| Rent machines and go on using them | `compute-pool up NAME --gpu RTX_PRO_6000 --at-least 2`, then `ssh -F` with the config it prints; `down NAME` ends them |
| Run a job with a time limit | `compute-pool run --help` has the flags and an example for each venue. Then `jobs` (every job on every venue, with its state), `job-status <id>`, `job-logs <id>`, `job-result <id> --into <new-dir>` and `job-cancel <id>`. Without `--venue` these ask every venue and use the one that has the job; when two have a job of that name they print both commands and do nothing, except that a job Colab refused never ran, so the name means the other one. A venue that cannot be read is named, never taken for "no such job", and until you name the venue nothing is cancelled or collected. Each answer ends with the next command (`next` in `--json`). A wrong verb or flag is answered with your own command corrected. `run --gpu A100` is read as `--accelerator A100`; a flag of `run` that comes after a command without a `--` is refused, since the command would have received it: put `--` before every command. |
| What a Colab job does | Uses `google-colab-cli`'s `Client` with an isolated ADC file (`adc_path` in `compute-pool.json`, default `~/.config/gcloud-colab/application_default_credentials.json`), pre-persists a deterministic `notebook_hash` UUID before allocation so retries recover rather than duplicate, verifies live hardware via `nvidia-smi`, collects and SHA-256-verifies declared outputs before calling `unassign(endpoint)`, and verifies removal from `list_assignments()`. `compute-pool sweep` touches only runner-owned expired endpoints in the lease journal, never external browser notebooks. Every run is carried by its own process: when the shell that waits for it is killed, the job goes on and `job-status` finds it. A job whose process is gone reads `unknown`, and `job-cancel` looks for its machine and releases it. `ls` and `sweep` put a machine that Colab granted late back under the job that asked for it. The `--input` files may come to 64 MiB in all, the most the Contents API takes; more goes through `dataset-put`. `--cores` beyond the shape (CPU 2, high-memory CPU 8, T4 2, L4 and A100 12, G4 48, V5E1 24, V6E1 44) is refused, naming the shapes that have them. Two high-memory CPU machines ran at once and a third was refused with HTTP 412 (tested twice, 2026-12-24). Before that day Colab had refused 14 of our 24 jobs, all 7 completed H100 requests among them, and retries up to an hour later did not help, so have the next venue ready. |
| What a GPU job on Azure's credit does | One container on one A100 80 GB (up to 24 threads and 220 GB; 4 and 32 GB unless you ask) or one T4 (up to 8 and 56 GB), with 483 GB of free disk on the A100 (measured 2026-12-25; Microsoft documents far less), billed by the second while it runs: $2.60 an hour for the default A100 size, $6.35 for the whole of it (2026-12-24, East US). The limit was two of each at once (two A100s ran together that day); a third is refused as `busy`, naming the running jobs that hold them. On 2026-12-26 Azure set our A100 limit to 0, and it still read 0 on 2026-12-27 with the T4 at 2: such a card is answered `refused`. `"cards": ["T4"]` under `gpu_jobs` in the venue file keeps it out of `prices`. It needs no GPU VM quota: Microsoft gives a sponsored subscription none, and the same subscription's Container Apps environment came with these four. The venue's `gpu_jobs` (`region`, and `group`, the resource group that keeps the environment) switches it on; the first job ever makes the environment, about 3 minutes, and each job then starts in 2 to 3. The command runs in a folder holding the inputs under their own names, in the PyTorch image unless `--image` names another public one that has `python3`. It does not run as root (`pip install` works, `apt` does not). Each `--output` path is saved every 5 minutes and again when the command ends, fails, hits `--timeout` or is cancelled, so write each finished piece to its own file: a job cut off keeps its last save. What cannot be saved (a dead link, a pipe) is left out and named in the job's reason, and an output deleted before the end comes back as it was last saved. `job-cancel` asks the job to save and end, within about half a minute plus the save; a second one ends it at once. A finished job states its cost as a range: the command's own seconds at the job's rate, up to the whole time since it was started; Azure's own figure is a day behind. Starts at the same moment can each find a GPU free: Azure then holds the extra jobs back until one ends, and their status says so (four A100 jobs on two GPUs, 2026-12-24, all finished). `job-result` checks the download's SHA-256, then has Azure delete the job's resource group, which takes a few minutes and needs no watching; an uncollected job is deleted by the sweep a day after the longest it could have run (`--ttl` changes that). Use past the credit goes to the card and no Azure setting stops it (a budget there only sends mail), so a start is refused unless the credit left covers four things together: the most this job can cost (its `--timeout` plus the 30 minutes the platform allows for starting and saving), the most every job not yet collected can cost, what every running machine can use from a day ago to its expiry, and 5% of the credit kept back because Azure's cost report runs up to a day late. It is also refused when the price, or a reading of the credit from the last day, is missing. These jobs and the sets below are checked: `az vm create` by hand starts a machine on the same credit unchecked, so read `compute-pool status` first, which says how long the credit lasts at the machines' hourly rate. The platform may restart its machines under a long job, so give one that runs for hours a way to resume from its own output, passed back with `--input`. |
| Stage datasets & checkpoints | `compute-pool dataset-put <name> <path> [--gzip] [--replace] [--note TEXT]`, `dataset-ls`, `dataset-show <name>`, `checkpoint-ls`, `checkpoint-show <id>`, `checkpoint-pull <id> --into <new-dir> [--gen GEN]`. Streams multi-GB immutable input datasets into `$HOV_DATASETS_DIR/<name>` and generation-manifest checkpoints (`$HOV_CHECKPOINT_IN` / `$HOV_CHECKPOINT_OUT`) over short-lived keyless V4 Signed URLs via `curl` (never `rclone` inside Colab VMs, which Colab revokes per `google-colab-cli#364`). The control plane independently verifies object size and server-computed MD5 in GCS before updating `manifest.json`, retaining prior completed generations. While `$HOV_CHECKPOINT_OUT/.complete` exists, the machine also uploads the folder every 15 minutes, when nothing in it changed for 10 seconds. If the job ends without its last upload (machine taken away, time limit, failure), the control plane copies that save to `kept.tar.gz` and commits it; it becomes the latest generation only if no other job has committed since this one started. `job-cancel` does the same when the local worker is gone. A checkpoint job takes at most `--timeout 705m`, because signed URLs end after 12 hours. |
| Label a machine at create time | `compute-pool stamp --owner <campaign> --ttl 3h --venue vast` (or `nebius`, `modal`, `aws`) prints the bare label, ready for `--label "$(...)"`; for AWS it is the value of `aws ec2 run-instances --tag-specifications "$(...)"`. Modal has no labels: the stamp is the app's name, `modal run --detach --name "$(compute-pool stamp --owner <campaign> --ttl 3h --venue modal)" job.py`, and since a name cannot change, `label` refuses there and `--ttl` must exceed the function's `timeout=`. Without `--venue` it prints the flags for every venue: `--label 'owner=<owner>;expires=<unix>;.s-<session>'` for `vastai create instance`; `--labels pool-owner=<owner>,pool-expires=<unix>,pool-session=<session>` and `--boot-disk-managed-disk-labels` (same value) for `nebius compute instance create`; `--labels` and `--timeout` for `nebius ai job create`; for Azure, `az group create --name pool-<owner>-<unix>-<6 hex>` (the random suffix keeps two sessions stamping one owner in the same second out of one group, since Azure's group create also updates) with `--tags pool-owner=<owner> pool-expires=<unix> pool-session=<session>`, then `az vm create` inside that group with the same tags, `--priority Spot --eviction-policy Delete --max-price <ceiling>` and the OS-disk and NIC delete options, and `az group delete --name <that group> --yes --no-wait` when the job ends (deleting the VM alone leaves its public IP, and without the delete options its disk and NIC, billing or in place). An owner is a campaign slug, which several sessions can share; the session is the first 8 hex characters of the renting agent session's id (`CLAUDE_CODE_SESSION_ID`, else `CODEX_COMPANION_SESSION_ID`, else `ANTIGRAVITY_CONVERSATION_ID`), left out when neither is set, so a session resumed after compaction can find its own machines. `compute-pool label` renews owner and expiry and keeps the session already on the machine; on Azure, renew the rental group itself: `label` refuses a resource inside one, because `sweep` goes by the group's tags. Other tools parse `owner=`, `expires=` and the trailing `.s-<session>` token (and the `pool-` keys), so a change to this format is a breaking change. Once the chat's vast.ai rentals of the last 24 hours pass $20, `stamp --venue`, and `up` or `each` for a new set (not with `--json`), add one line on stderr with the sum and the advice to profile the program before renting more of the same. The sum comes from what `sweep --tell-idle` writes down, so without that timer there is no line. `stamp` also leaves it out when stdout and stderr share a pipe, as in `$(... 2>&1)`, where it would end up in the label; do not send both to one file and read the label from there. A vast label of up to 77 characters with `.` in it has not yet been read back from a real rental. |
| What is billing now | `compute-pool ls`: every vast instance, every Nebius instance, disk and job in all regions (one Nebius sign-in), and on Azure (one sign-in) each resource group tagged `pool-owner`/`pool-expires` as one `group` row naming the VMs, disks, snapshots, public IPs and GPU job in it, plus every VM, scale set, disk, snapshot and public IP outside such a group with its own tags, and every running Modal app (a deployed one only while it has containers), with owner, expiry and renting session from its labels or tags. A venue with `"list_adapter": "aws"` adds every EC2 machine (list or Spot price, average CPU over the last hour), disk and snapshot in its `regions`, or in all regions when it names none (20 s instead of 8); owner and expiry come from the tags `pool-owner`/`pool-expires`, else `owner` and an `expires` date. It is read only unless the venue says `"stop_expired": true`: then `label` works there, and `sweep --apply` stops a running machine past its own end (see Clean up). With `"delete_expired_snapshots": true` as well, it deletes a snapshot past its own end. Nothing here deletes an AWS machine or disk: do that by hand, for they bill on. On such a venue a machine whose end is more than a day off is marked in the list. Addresses, databases and other AWS services show only in the `--days` bill (a machine rented there on 2026-12-23 was in no list for five days and $109). `EXPIRED` and `UNLABELLED` rows print first; the known $/h is summed (Nebius, Modal and Azure job rows carry no rate). An Azure machine's rate is its list price, asked again after a day, or an estimate from its threads when none ever came ($0.07 a thread, $1.10 on a GPU size). Azure is read over the whole subscription with `az rest`: the sign-in helper sets a default resource group, so `az vm list` and `az resource list` there show that group alone (0 of 16 machines on 2026-12-25), and a machine started without our labels was in no list. A running vast rental reads `IDLE NOW` when its `gpu_util` is 0 and its `cpu_util` is under 50 / `cpu_cores_effective` (half of one of its cores: `cpu_util` is a percentage of the rental's own cores, so a 3-core rental read 0.24 idle, 33.6 with one busy process and 66.7 with two), else `busy`; the idle ones and their $/h are totalled at the end. vast's readings trail the machine by 20 to 150 s and are often plainly wrong (0% CPU for three machines whose 208 and 384 threads were all busy, 2026-12-27), so `ls` asks a machine itself, over ssh for three seconds, whenever vast calls it idle or shows 64 threads or more under three quarters used with an idle GPU; `by vast's reading` on a row means it did not say, and `GPU not readable` that its driver is broken or missing. `54 of 128 threads in use, more are waiting` is a host whose other tenants have the threads you pay for: work there waited 45% of the time, against 6% or less on 20 other machines. A machine of 64 threads or more with an idle GPU and under a quarter of its threads working shows `26 of 208 threads in use, GPU 0%`, and the end of the listing says what the unused share costs: on 2026-12-27 a proof program whose 208 threads all waited for one lock paid $0.84 an hour for 2 of them, while it read `busy` or nothing at all. Started as 13 processes of 16 threads it finished within half an hour. Some hosts send no readings: vast then shows 0% CPU, 0% GPU and a memory limit of 0 (2026-12-24, on a machine at load 384). `ls` asks such a machine too; one that does not answer says `load not reported`, with the `vast-ssh` command to try. `--json` carries `session`, `idle_now` (`null` when not running or a reading is missing), `load_unreported`, `load_from` (`machine` or `vast`), `threads_in_use`, `cpu_wait`, `underused`, `crowded` and the three readings. |
| What another batch costs | `compute-pool ls` groups current machine rates and estimated cost to label expiry by venue and owner (`exposure`). Stopped Vast instances, unpriced resources and time past expiry are excluded from the projection. For running Vast rentals with the same GPU count, GPU model, effective thread count and tier under one owner and session, `scale_checks` compares the full rate to the cheapest half (rounded up). Their ratio is the increase in saved output per hour needed to keep machine cost per unit flat, **if** they do the same work. A deadline can justify paying more. |
| What was spent | `compute-pool ls --days 3` adds posted Vast charges and Azure costs by campaign and service, and the whole AWS account by service for one cent a call (`usage`, 1–7 UTC days including today). Includes deleted rentals and Azure model calls, before credits. Treat posted charges as provisional: even after deletion and two identical reads, Vast can revise them. Azure and AWS can lag a day. With `--json`, each Vast owner’s `instance_usd` maps known rental IDs to posted dollars in the requested window, already included in `usd`. Join only to results from that machine and period. Missing IDs are not zero cost. Labels and stamped resource group names identify campaigns; other charges are unattributed. An incomplete bill returns exit 1 and leaves that venue out of `usage.venues`; unsupported venues are listed separately. |
| Clean up | `compute-pool sweep` lists the labelled resources past their own expiry; `--apply` destroys them, instances, jobs and Azure groups before disks, snapshots and IPs; an Azure group goes whole (`group delete --no-wait`, its contents with it), a Modal app with `app stop`, a loose Azure resource by id, after a re-read of its group's tags (a resource that now sits in a rental group is kept). When `az group list` fails, `ls` lists no loose Azure resource at all, since a VM in a renewed group would otherwise read as loose and expired. A loose public IP still attached to a NIC its VM left behind cannot be deleted; the sweep reports that failure. Right before each delete it reads that resource again and keeps it (`kept:`) when its labels changed since the listing or it is gone; `label` and that check-then-delete share a lock on this host, so a renewal through `compute-pool label` on the same host never loses to a sweep already running there. A renewal from another host, or through the vendor's own tool, can still land in the second between check and delete, so renew with `compute-pool label` on the host that sweeps. An unlabelled resource is reported and never destroyed: label it (`compute-pool label <venue> <id> --owner <owner> --ttl 2h`, `--kind disk` for a Nebius disk) or destroy it by hand. `--grace 30m` leaves a resource alone until 30 minutes past its expiry and lists it as inside the grace, so a job that overran can finish or be renewed. A host that runs `sweep --apply --grace 30m` on a timer destroys an unrenewed rental half an hour after its expiry, whether or not the job is done: give `--ttl` the job's length plus margin, and renew with `compute-pool label` before it lapses. On an AWS venue with `"stop_expired": true` the same run stops a running machine past its end and grace, after the same second look, and leaves its disks, which bill on. It starts again with `aws ec2 start-instances`, after a `label`. Some machines are never stopped: one in an Auto Scaling group (the group would delete it), a type with disks of its own, such as i4i or g5 (AWS wipes those at a stop), and what AWS refuses to stop, which is one-time Spot, its default, and a machine with stop protection. Such a machine bills until you end it, so the sweep exits 1 for it once a day. An end that is no time (0, `never`, a compact date) counts as none. With `--tell-idle`, the chat of such a machine hears once a day, and a chat hears once for each end it set more than a day off, since nothing else would stop a machine forgotten before then. With `"delete_expired_snapshots": true` too (since 2026-12-30), the sweep deletes a snapshot whose own end has passed, after the same grace and second look. It does so only where a Recycle Bin rule of the region keeps every deleted snapshot for 7 days or more, because a snapshot can carry the end of its machine, copied with the tags, and be the only copy of the work. Without such a rule it deletes nothing, exits 1 once a day and prints the `aws rbin create-rule` command that adds one. `label` moves the end of a snapshot too. The sweep prints the command that brings a deleted one back, and with `--tell-idle` sends it to the chat named in its tags, again at the next sweeps if that fails. A snapshot in the bin still bills and is in no `ls`: `aws ec2 list-snapshots-in-recycle-bin` shows it. |
| Be told before a credit runs out | Past an Azure credit the card is charged. `compute-pool` stops its own rentals before that, but a machine made with `az vm create` and hosted-model calls go on. Give the credit `"page_at": [0.2, 0.05]` in the venue file, beside its `since`, and `sweep --apply` posts one message through `scripts/discord-notify.sh` when a fifth is left and one more at a twentieth. It reads the bill after the deletes, so the bill never holds one up. A dry run prints the line and sends nothing. The sweep exits 1 when a message cannot go out, and when Azure gives no reading and the last one is missing or a day old, so a timer with a failure alert reports both. The share is of money spent, not of what running jobs still hold, and Azure's figures run up to a day behind. Only a venue's first credit with a `since` is watched, and only for its amount: past its `expires` date nothing is sent. |
| Be told that a machine waits for work | `compute-pool sweep --apply --tell-idle` looks at every running vast machine, and when one does nothing at two sweeps in a row (GPU 0%, no thread at work, under 0.2 MB/s of traffic, and again in two looks 20 seconds apart) it sends the chat that rented it one message through `hov`, once an hour while it lasts; a chat that has ended is started again to read it. Only the machine's own answer counts, not vast's figures. It ends nothing, and leaves the machines of a set to the set. When nobody can hear (no chat on the label, one this host does not know, or one that waits for its user), the sweep says so and still exits 0; it exits 1, once a day, while no message can be sent at all. Each sweep also writes down what every machine used (`~/.local/state/compute-pool/use/YYYY-MM.jsonl`), and `ls --days` then says which share of each campaign's money went to work. Without the option nothing is looked at or sent, and without `--apply` it only prints which machines are idle now. |

Every read verb takes `--json`. Exit status: 0 ok; 1 a venue read failed (the
rows that did read still print); 2 a usage error or a malformed venue file. A
job adds 4 refused, 5 every GPU is taken, 6 its command failed, 7 cut off,
cancelled, unknown, or not finished when `job-result` asked.

### A small offline job after checking home capacity

`compute-pool run --venue included --accelerator T4 --key trial --timeout 20m --input train.py --output score -- python3 train.py` checks Kaggle's weekly quota first. Add `--plan` before `--` to see the choice without uploading or starting work. If the job does not fit Kaggle or its quota cannot be confirmed, the other option is the Colab subscription. No cash, Azure credit or VM fallback. Only use this route when either provider may keep the files. A quota reading is not a reservation. Once an attempt is bound to a venue on this host, the same key goes back there, even if a reply was lost. Keep the original venue for work that needs it; omitting `--venue` still means Colab.

For Kaggle only, set `job_adapter` to `kaggle` (older CLIs then skip it for rental operations), `account` to the authenticated user's slug and `tool` to the Kaggle CLI (or its credential wrapper) in the host venue file. The CLI needs `quota --csv` and versioned kernel output. `status` and `prices --gpu T4 --duration 2h` show weekly hours (`weekly_options` separately from dollars and subscription units). `run --venue kaggle --accelerator T4` requires two T4s, not one card with combined memory. `TPUV5E8` requests a TPU slice. Use at most 12h GPU or 9h TPU. The session timeout includes setup. Kaggle keeps a private, internet-disabled script containing argv and up to 512 KiB of named files. Never send secrets. Output files must be ordinary files with distinct plain names. `jobs` lists runs submitted here, not other notebooks. `job-logs` has the last 64 KiB after exit, `job-result` checks hashes from the pinned version before handing over files. Stop a session in the Kaggle UI (`job-cancel` gives the link). Nothing is deleted by `sweep`.

For a GPU job with a CPU-heavy simulator, use the same pair of flags for pricing and renting: `compute-pool prices --gpu RTX_5090 --cores 16`, then `compute-pool up sim --gpu RTX_5090 --cores 16`. With `--gpu`, `--cores` is the minimum usable CPU threads **per new machine**, not per card. `--count` and `--at-least` still count cards. `each` works the same way. A short quota can cost a startup, but the new machine is rejected before user setup. The requirement carries over on repeat calls. Use a new set name to change it. It is an admission check, not a CPU reservation or a reason to evict an existing machine.

### Sharing CPUs on a checked batch: `split`

Use this for independent, repeatable CPU cases with read-only inputs, a bounded runtime and an additive measure of useful work. Both setups must use the same starting point and quality checks. Choose a split that fits memory. A program that ignores its thread budget, writes a shared result or makes a paid request for each attempt is not a fit.

```bash
# On this machine, including one rented by hand. Add --hourly USD for the assigned share's rate.
compute-pool split cases.txt --cores 16 --split 4 --check ./verify --out results -- ./solve {}
# Or on a set: each line of batches.txt names a case file inside ./kit.
compute-pool each solve batches.txt --kit ./kit --cores 64 --per 16cores --split 4 --check ./verify -- ./solve {}
```

On a host without the CLI, copy `bin/compute_split.py` and substitute `python3 -I compute_split.py` for `compute-pool split`. With `each`, the worker goes into the kit snapshot. A batch is one unit for timeout, retry and collection. When a machine restarts with a partial batch still on disk, the worker keeps it under `interrupted-*/split` and starts a fresh comparison. A lost machine cannot bring back uncollected output. Use a fresh set name when changing the kit or share of an active split list.

- `--at-least` filters advertised threads. Choose `--per` from the usable quota: a container can expose every CPU but allow less than the listing. A new host below a split share is rejected and the provider can charge for that startup. For a day, `prices --cores` and CPU sets use a lower observed quota for the same Vast machine, CPU model, listed cores and card count. This also works for a labelled hand rental when `ls` already asks for its load over SSH and reads a numeric cgroup v2 CPU limit (`quota_cores` in JSON). Low load alone never sets a limit. Prices mark a shortfall; sets skip offers they would reject at boot, check the price ceiling per usable thread and rank by the shares the remaining work can fill. New machines still have to pass the live check.
- Each batch file contains distinct case names, one per line. A standalone `{}` argument gets the literal name, otherwise it is appended. The solver writes into its own `$OUT` and must honor `OMP_NUM_THREADS` (use a wrapper if it takes a thread count as an argument). Both programs run from the same working directory. Reserve `log` in each output for the worker.
- The checker receives the case name and `$OUT`. Check the actual answer, then print one finite nonnegative number and exit 0: e.g. `1` for an accepted solution, or the improvement over a fixed reference. Zero means a valid attempt with no gain. Exit nonzero for an invalid answer. Check returned files again locally before trusting a rented host.
- Put representative cases first. Below 4N cases the worker runs them one at a time. Otherwise it picks half of each of two groups of N at random, rounded up, at least three or all if fewer. It runs those cases one by one at full threads and the entire group at `floor(threads/N)` threads per case, reversing the order for the second trial. It charges the whole split time but counts only matched work. Switching requires at least 90% of matched work and 25% savings per matched unit in each trial and overall. Rejected trials fill in all missing controls.
- On Linux with at least eight assigned threads, if the ordinary split needs both hardware threads on some visible cores, the worker also tries a smaller total budget on a positive control. It uses the count of physical cores visible in its CPU affinity, shared across the same N cases. This changes `OMP_NUM_THREADS`, not CPU pinning or the rental size. With incomplete topology or too few cores for N cases it skips that trial. `--trial-threads N` gives an explicit total instead; `0` disables it. The smaller budget must meet the same checks and beat any qualifying ordinary split. The extra pilots share at most a tenth of the managed time limit and are skipped if the estimated remaining work needs that time. A timed-out pilot loses. See `calibrated_saving` for its comparison, not `saving` (ordinary split or challenger). Check the whole-batch cost: a losing trial still costs time.
- A full win with positive work on the remaining cases lets the next similar batch use one **fresh** comparison when that setting is the sole winner. That shorter test cannot renew the hint. Hints last a week on the launching machine, scoped by CPU model, command, checker, challenger and thread settings. `each` fingerprints the kit and setup; standalone `split` fingerprints the working directory name and executables, not dependencies, inputs or environment. Use `--cold` to bypass history in either command. A remote worker's report is a hint, not a trusted score.
- If neither pilot makes progress, `--challenger ./other` lets a different executable compete at the split width with the same arguments and checker. It must first make progress where both settings stalled. On a second group the original split must still be stalled, and the challenger must improve on a zero control or pass the cost and quality checks on a positive control. A challenger never skips these checks, even after winning. Without a challenger, a stall keeps the normal full-width attempts. **Return zero for numerical noise** in the checker: the worker cannot know which improvement matters.
- After selection each free slot starts the next case. If a split fails, active cases finish and only failed and unstarted cases run at full threads. Control failure exits 6.
- `report.json` (`split/report.json` in each unit) records each trial with its zero-based `matched` case indices, every attempt and the path to the best checked result for each case. The total counts each case once but times all attempts and checks. Dollar estimates use the supplied hourly rate or the host rate divided by worker slots. These exclude boot, idle time, transfers and earlier attempts of a retried batch. Compare the **whole batch** against an unchanged run and the provider bill before generalizing a pilot saving.

### What a Vast rental returned

**Before exchanging answers**, copy a finished directory from its producing instance. Keep the launch kit (including settings) and starting inputs unchanged locally.

```bash
compute-pool pull "$INSTANCE:job/out" --into returns --solver ./kit --starts ./initial \
  --check ./verify-return --since "$FIRST_UTC_DAY"
```

Each pull streams files from Python 3 through `vast-ssh` with the numeric instance ID, ignoring inherited `VAST_SSH_URL`. If the connection fails before any files arrive, it tries the same instance's relay. It accepts up to 8 GiB, 65,536 entries and 16 MiB of headers per pull. Split larger returns into separate finished directories. Each fresh private directory contains `files/` (regular files, not links or devices) and `origin.json` with per-file hashes. Keep the originals separate; merge copies only after verification. An interrupted copy stays under `.incoming` without a final receipt. The receipt identifies the sending rental, **not** who first made the files. Never score returned copies of shared work.

The trusted local `CHECK FILES STARTS` runs in the caller's directory, with absolute paths. Validate the entire return as data, including coverage and completion; exit nonzero on errors. Print one JSON object mapping unique case names to finite nonnegative gains. Credit a missing answer zero only if the run is complete and the benchmark defines it that way. The build fingerprints the supplied solver file or directory; the target fingerprints the starting file or directory and checker executable. Include dependency versions in the kit or inputs. Across verified pulls, the bill counts the highest gain per case once. Mixed builds, targets or failed checks need a complete `outcome` to restore pricing. A manual snapshot takes precedence. Without `--check` and `--since`, `pull` only records provenance; `--solver` and `--starts` are then optional.

`compute-pool ls --venue vast --days 3` matches each instance's latest posted charge to its outcomes, even after deletion. `each --split` records the worker's provisional gains, taking the best score per distinct case for a given build. It omits mixed builds rather than guessing how to divide one bill. For a hand rental or to replace worker claims, pipe the **whole** locally verified snapshot to the CLI on the machine that runs `ls`:

```bash
# gains.json maps each case name to its best gain over the same fixed reference.
compute-pool outcome "$INSTANCE" --since "$FIRST_UTC_DAY" --target "$REFERENCE_ID" --build "$SOLVER_REV" gains.json
```

Use the creation day (YYYY-MM-DD), a version of the inputs, scorer and units as the target, and the exact solver revision and settings as the build. Save only results that can be traced to this rental before outputs are merged or copied between machines. Each import **replaces** the previous snapshot. No commands or case names are sent to the provider. Use a window covering the first day: an incomplete date range, split ownership, nonpositive bill or zero gain gives no rate. A missing report or charge is unknown. Rates include that instance's posted costs, not failed starts on other instances. Per-instance gains against one benchmark are not additive across machines.

### Compute sets: `up`, `each`, `wait`, `down`

A set is a named group of rented machines. One process per set, its keeper (`bin/compute_sets.py`, a transient
user unit `compute-set-NAME`), reads what is wanted, what the vendor lists and what each machine did, and takes the
next step. It can be killed at any point. `bin/compute_runner.py` is copied to each machine and runs the commands there.
State is under `~/.local/state/compute-pool/sets/NAME/`: `spec.json`, `state.json`, `units.jsonl`, `log` and `ssh`.

| What happens | What the keeper does |
|---|---|
| A new set | Buys one machine. Buys the rest when its setup and first unit have worked, or that unit has run 5 minutes. Buys no machine that would start after the list is done. Two setups that fail in a row, or four machines that never answer or die before they gave anything, end the buying (twice that once one has worked). The next result home starts the count again; without a list, an hour of answering does. |
| Which machine | Price, with the image download spread over 3 hours, by a rough speed for the CPU or the card. Once units have finished, by what each model did on this list; a model not timed yet is compared with those that were. Among cards within a tenth of the best, the lowest price an hour, since setup and idle time cost by the hour. The usual ceiling, 1.5 times the first machine's price, rises with the speed of the card, to three times that at most. A host that failed is left out for a day. The log says when a card that is dearer an hour was bought and why. |
| `--gpu-mem N` without `--gpu` | Any NVIDIA card since Ampere (2020) with that much memory, on an x86 host. With the default image the host's driver must be 570.211.01 or newer: the image loads its own driver library over an older one, and consumer cards then find no CUDA. Mining cards (`CMP`) are left out: their speeds on paper are not what a program gets. |
| A rental that others beat | After a `vastai create instance`, and after the first machine of a set that names its cards, `compute-pool _advise ID` compares the machine with every card on offer in machines of as many cards. When one with at least half the memory should do the work for 25% less, and that is $0.25 an hour or more, the chat in the label gets one message that names up to three, each with its price, its offer and the hours it would take next to yours; once a day for each kind of card. Bids, and images without GPU software, are left alone. `VASTAI_NO_HINT=1` turns it off for a rental by hand. Over every pair of the eleven cards measured on 2026-12-31, and eight on a search, the card it would have named was cheaper for the work 98 times in 100. |
| A create without a clear answer | The attempt is written down first and sent once. The vendor's list decides; nothing else is bought for that place until three reads over 4 minutes agree. A refused create that left a machine, and a second machine for one ask, are deleted. A list in which all of the set is missing at once is believed after 15 minutes. |
| The kit | Copied into the set's folder when the command is typed, so every machine runs the same one whatever is edited later. A new kit or setup, given with `each` or `up`, drops the units that had not finished. A link that points outside the kit is left out and named, because its host can read everything it is sent. |
| A piece near its `--timeout` | At 80% of the limit, with nothing in `$OUT/save` and $1 or more paid for the late pieces of one machine, the log and the chat that owns the set are told once a list. The limit travels with every visit, so typing the command again with a longer `--timeout` reaches pieces that are running (on machines set up since 2026-12-31). |
| A list that does not work | When the first three units fail twice each, the list ends. A set made by `up` keeps its machines. |
| Results cannot be written here | Nothing more is bought or handed out. After 10 minutes a machine with nothing left to run is stopped with its results on it; typing the command again brings them home. |
| A file that cannot be copied home | The machine first gives itself the right to read it. If that fails, that unit has failed with exit 23 and the reason in its log; no other unit waits for it. |
| What a host answers | Checked: only names this side gave out are copied, and no links or devices. |
| A machine vanishes | Its units go back in line, with what they kept in `$OUT/save` (a folder or one file). A unit that was running on four machines that died is given up. |
| A machine goes silent | With units to run, it is replaced after 25 minutes. When none answers, the fault may be on this side: after an hour (25 minutes for a machine alone) they are stopped with their disks kept, and one new machine is bought to tell. If it answers, the old ones are started again before anything else is bought; if not, they are tried again at growing intervals for 24 hours. A silent machine without units is stopped after 6 hours. |
| The vast balance runs out | Nothing is bought or ended. Machines are started again once there is a balance. |
| The Azure credit runs out | Azure stops nothing and charges the card, so the keeper stops. Spent means that what is left, less what everything running there may still use, no longer covers 5% of the credit and two hours of one more machine; a reading over a day old counts as spent. The reading can be over an hour old, which is what the 5% is for. Nothing more is bought, started or handed out, and what runs is let finish. A set made by `each` then ends as `failed`, and the same command with `--venue vast` runs the rest. If results are still on a machine because they could not be written here, or it went silent, it is stopped with its disk kept for 24 hours: type the same command again and they come home first. A set made by `up` stays until `--idle` or `down`, so end a busy one yourself. Without `"since"` on the credit in the venue file nothing is checked. |
| Nothing to do | A set made by `each` ends. One made by `up` stops a machine after `--idle` (15 minutes, or 5 on a set that has run a list): no unit, under half a core, under 50 kB/s of network and no GPU load by a program that has the card open (a killed program can leave memory and a flickering load behind), all read on the machine. Its disk is kept for 24 hours. A new list starts as many as it needs, `up` starts all of them, and one whose cards were rented to someone else meanwhile is replaced. An idle machine deleted by hand, with `vastai destroy` for example, is not replaced until a list or `up` asks for one; one lost at its work is. With none left the set is `stopped`. |
| `--for` is over (3 days) | A set made by `each` ends. One made by `up` stops its machines and keeps the disks for 24 hours. |
| This workstation is off | Machines carry on. A vast machine stops itself after an hour without a call when it is idle, and after 6 hours whatever it runs, with its disk kept. An Azure machine does not. On return the sweep starts the keepers again, and leaves their machines alone for 6 hours past the lease. |

Tried on 2026-12-27: vast machines were usable 1 to 1.5 minutes after they were asked for, Azure ones 2 minutes. The same
96 units cost 7.3 times as much per unit on an Azure D32als_v6 as on a vast Xeon E5-2673 v4, and each took 11% less time.
Two of our own programs, timed the same day on whole machines, put Azure at 5 to 6 times the cheapest vast machine. The first column is one search of a
683-vertex Ramsey graph on 16 threads, the second one routing search of 4 million steps on one thread:

| Machine | $ an hour | Ramsey search | Routing search |
|---|---|---|---|
| vast EPYC 7B13, 256 threads | 0.80 | $0.0012 | $0.000029 |
| vast EPYC 7K62, 96 threads, unverified | 0.38 | $0.0015 | $0.000033 |
| vast EPYC 7742, 256 threads | 0.87 | $0.0015 | $0.000036 |
| vast EPYC 9654, 384 threads | 1.74 | $0.0016 | $0.000035 |
| vast Ryzen 9 9950X3D, 32 threads | 0.25 | $0.0017 | $0.000032 |
| vast Xeon E5-2699 v4, 88 threads | 0.35 | $0.0018 | $0.000062 |
| vast Xeon 8163, 96 threads | 0.47 | $0.0028 | $0.000095 |
| Azure D64als_v6, 64 threads | 1.66 | $0.0067 | $0.000143 |

The same goes for cards: time your own program before you rent many. A card is rated before it has run anything as (memory speed x vast's deep
learning score) ^ 0.3, both taken for the usual host of that card. On 2026-12-31 eleven kinds of card did four language-model jobs (answering and
training with a small and an 8B model) and eight did the search below. Over every pair and trio of them at the day's prices, buying the lowest
price an hour cost 13% more than the best choice on the model jobs and 22% on the search; this rating cost 4% and 19%. It was fitted
on those same jobs: fitted without the job it was then tried on, it still won on all four model jobs, but not on the search (24%). A ratio of two cards was
off by a quarter as a rule, and the numbers it is made of promise two to three times too much of a big card when taken whole. By speed on paper a 3080 Ti gave a quarter more for a dollar than a 5090;
on the No Three in Line search it gave about half as much (one machine of each, 2026-12-27).
Azure had no capacity for the newer als_v7 sizes that day; the keeper goes on to the next size or region by itself.
A machine can be busy and still be the wrong size. A packing search whose steps run on timers took 455 s a piece with all 384 threads of a $1.34
machine ($0.17 a piece). Two pieces side by side on 192 threads each took 545 s, so $0.10 a piece (14 pieces, 2026-12-28; not the same pieces, and
each got about 40% less searching). `compute-pool ls` cannot show this; the program's own log can.

The idle limits come from a replay of one day of real demand, 32 busy machine-hours out of 90 paid. Stopping after 5 minutes would have cost
61% of what was paid, after 15 minutes 73%, and after an hour 89%, with the last result at the same minute each time.

Not in it, on purpose: bids (on the longest GPU search here they cost more per finished unit than ordinary rentals, and
two thirds of the machines finished nothing), a spending cap, dependencies between units, and a pool shared between
campaigns. When another set here has a matching idle machine, `up` and `each` say so before they rent.
SkyPilot and dstack were read and not used: neither bids above the floor on vast, and SkyPilot copies
cloud credentials to the machines it rents unless told not to.

Tests: `tests/compute-sets.test.py` runs the real keeper, runner and rsync against fake vendors that lose
answers, make machines twice, refuse lists and take machines away, and against hosts that lie.

- **Compare the same saved work.** For a resumable GPU job, `prices --gpu H100
  --duration 2h --bid-yield 0.6` estimates how long Vast bids need to do two
  on-demand hours of work when they save 60% as much per paid hour. Measure
  this ratio on the job, counting failed starts. The default, 1, assumes no
  loss. `bid_comparisons` shows the hourly break-even bid, not an offer to
  buy. Price repeat transfers, extra disk and retries separately. If a create
  times out, reconcile the label in inventory before buying again.
- **`vastai search offers` says so too.** Of 11 agent threads that searched vast
  directly from 2026-12-08 to 12-23, 10 had this advice in view, as did both
  Antigravity chats that did. So the wrapper prints one stderr line naming
  `compute-pool prices` on each search, except where stderr is merged into
  `--raw` output. `VASTAI_NO_HINT=1` drops it.
- **gpuhunt was compared and is not used.** dstack's price catalog (0.1.38,
  2026-12-08) adds a whole disk to vast's price and serves Nebius from an
  offline catalog that lagged the live spot price on 2026-12-06. `prices`
  reads vast's search and Nebius's spot API directly, both without a key.
- Nebius's spot API answers Python's default User-Agent with 403; `prices`
  sends its own.
- Offer ids churn within minutes: search again right before
  `create instance`.

## fal.ai model runs: `fal-api`, live money

`fal-api` (`bin/fal-api`, a shim to `fal_api.py`) is a stdlib client for
fal.ai's queue (`queue.fal.run`), storage (`rest.fal.ai` and the
`v3.fal.media` CDN) and Platform API (`api.fal.ai/v1`), so agents can find a
hosted model, price it, upload its inputs, run it and collect the result. No
vendor package is installed; the upload flow follows `fal_client` 1.0.3's
source. `fal-api --help` is the command surface.

**This spends real money.** `run`, `submit` and `upload` spend credits with no
prompt. Price a model before running it:
`fal-api api GET /v1/models/pricing -d endpoint_id=<id>` gives the unit price,
and `fal-api api POST /v1/models/pricing/estimate --body <file>` with
`{"estimate_type":"historical_api_price","endpoints":{"<id>":{"call_quantity":1}}}`
gives a per-call estimate. The two can disagree by far: for
`minimax/h3-max/recast` the first said $0.05 per unit and the second $4.52 per
call (both read 2026-10-23), so read the model page for what a unit is.

| Step | Command |
|---|---|
| Find a model | `fal-api api GET /v1/models -d q=kling -d limit=20`; `--paginate` follows `next_cursor` (20 pages unless `--max-pages`) and warns on stderr. |
| Upload an input | `fal-api upload clip.mp4` prints the CDN URL under `data.url`; pass it as the model's `video_url` or `image_url`. Up to 100 MiB goes through a short-lived CDN token; larger files (to 4 GiB) go through a signed upload URL, a path not yet exercised live. A 32-byte upload was fetched back byte-identical on 2026-10-23. |
| Run and wait | `fal-api run fal-ai/flux/schnell -d prompt='a red cube'`, or `--input in.json` (`-` reads stdin) for nested inputs; `-d` sets string fields on top. It polls every `--poll` seconds (default 5) for up to `--wait` (default 600, at most 1500, under the Bash tool's 30-minute ceiling). |
| Long job | `fal-api submit <endpoint> --input in.json` prints `request_id`; then `fal-api status <endpoint> <id> --logs` and `fal-api result <endpoint> <id>`. |
| Cancel | `fal-api cancel <endpoint> <id>`; a request that already finished counts as success. |

Rules that bite on the first call:

- **Pass the full model id to every verb.** Submission goes to the whole id
  (`fal-ai/kling-video/o3/pro/video-to-video/edit`); status, result and cancel
  go to its first two segments (`fal-ai/kling-video/requests/<id>`), and the
  wrapper builds both from the id you give. Asking for status under the full
  id answers 405 (observed for four deep ids on 2026-10-23).
- **A `timeout` leaves the job running and billing.** The error carries the
  `request_id` and the `status` and `result` commands to continue; collect it
  or cancel it. `model_failed` means fal finished the request with an error
  (its `error` and `error_type` are in the output).
- **Submissions are sent once.** A 5xx or transport failure on `submit` (or
  `run`'s submit) is not retried, because fal may already have queued it:
  check fal.ai/dashboard/requests before submitting again. Reads retry
  transient failures; a 429 is retried everywhere.
- **`billing`** (HTTP 402, or a 403 whose message says balance, locked,
  billing, credit, top up, payment or insufficient) means top up at fal.ai/dashboard/billing; retrying will not help.
  The mapping is inferred from those words: fal's real out-of-credit body has
  not been seen yet, so a plain `forbidden` may be the same condition.
- **The key goes only to fal's hosts.** It is sent to `queue.fal.run`,
  `api.fal.ai` and `rest.fal.ai` only, the CDN token only to `v3.fal.media`,
  and never through a redirect (`redirect_refused`). Queue URLs are built from
  the endpoint and a checked request id, never taken from a response.
  `fal_webhook` is refused: it would send the output to an arbitrary URL. All
  output is scrubbed of the key.
- **Platform API writes need `--confirm-destructive`.** Under `api`, GET and
  the pricing estimate POST run as-is; every other write (keys, secrets,
  compute, apps) is refused before any key read unless the flag is given,
  spelled in full, and the shell guard prompts on it. The flag is an
  invocation guard, not human approval: get the operator's word first.
- **Exit codes:** 0 success, 1 fal or the credential chain refused (read
  `error.code`: `auth_failed`, `not_found`, `wrong_path`, `invalid_input`,
  `rate_limited`, `billing`, `forbidden`, `server_error`, `timeout`,
  `model_failed`, `credential_unavailable`, ...), 2 invalid input or a missing
  confirmation. `credential_unavailable` means bws failed to answer: retry,
  never re-seed.

## Credentials and permissions

- GSC and GA4 use the same service-account credential chain (see Per-host
  configuration). Keep the runtime JSON mode 600, outside the repository, with
  only the scopes and roles needed. A historical read-only check confirmed GSC
  site access and GA4 data reports; it is not a fresh access test.
- A historical IAM check recorded this finding: exactly one
  user-managed key exists for the inspected service account, matching the runtime
  copy. This is dated evidence, not a fresh inventory; inspect current key metadata
  before proposing rotation or concluding that duplicate keys exist.
- `dfs` credential resolution order: env → **bws (canonical)** → `~/.secrets` →
  the file named by `DFS_LEGACY_ENV` (deprecated legacy dotenv source; skipped when unset). `dfs --where` names the
  source it resolved — run it before believing a 401.
- `~/.secrets` carries TWO DataForSEO pairs and only one works:
  `DATAFORSEO_LOGIN` / `DATAFORSEO_PASSWORD` is live;
  `DATAFORSEO_API_USER` / `DATAFORSEO_API_PASSWORD` is stale and returns
  `40100`. Both are in bws under the working names.
- `exa-cli` credential resolution order: env (`EXA_API_KEY`) → **bws
  (canonical)** → `~/.secrets` — the same order as `dfs`. `exa-cli --where`
  names the source it resolved and never prints any part of the key; the bws
  hop is bounded at 30 seconds separately from the request timeout.
- `vastai` credential resolution order: env (`VAST_API_KEY`) → **bws
  (canonical, key `VAST_API_KEY`)** → `~/.secrets`, the same order as `dfs`
  and `exa-cli`; `vastai --where` names the source and never the value, and
  the bws hop is bounded at 30 seconds. The stored key is the scoped
  `agent-wsl-host` key (no user write, no billing write, 2FA off); the vendor's
  plaintext key file is refused, and one left behind draws a warning naming
  its path. Rotation is console-only: mint a new key there, then
  `secrets.sh seed VAST_API_KEY`. The agent ssh key `vastai-agent@wsl-host`
  is `~/.ssh/vastai_ed25519`; `vast-ssh` uses it by
  default.
- `fal-api` credential resolution order: env (`FAL_KEY`) → **bws
  (canonical, key `FAL_KEY`)** → `~/.secrets`; `fal-api --where` names the
  candidates and never reads the value. The stored key uses fal's Full access
  preset (the ADMIN scope), all models, no expiry. Rotation is dashboard-only
  (fal.ai/dashboard/keys): mint the new key, replace the bws value, delete
  the old key there.
- Firecrawl has one live credential, `FIRECRAWL_API_KEY` in `~/.secrets`, not
  in bws (the official `firecrawl` CLI reads it from the environment;
  `firecrawl --status` prints the auth source, concurrency, and remaining
  credits without the key). The second key the 2026-09-04 vet found, embedded
  in the retired hosted MCP URL, is no longer in `~/.claude.json`; if the
  Firecrawl dashboard still lists it, revoke it there. `~/.secrets` uses
  `export`-style lines, so a line-anchored `^FIRECRAWL_API_KEY=` grep reads
  the present key as absent — the same false negative that once made a
  working DataForSEO pair look dead. `firecrawl-cli` reads the key from its
  environment only, and its keyless and Firecrawl Local legs branch on that,
  so moving the key into bws (the 2026-09-04 ideation's idea 1) is not
  planned: nothing has failed for want of it.

### GCP: use the headless service account, never ask for a login

Provisioned 2026-09-12. **Do not hand the operator `gcloud auth login`** — human
Workspace accounts (`operator@`, `admin@example.com`) fail non-interactively with
`Reauthentication failed. cannot prompt during non-interactive execution`, because
Workspace forces periodic interactive re-login. Service-account keys do not expire
that way.

```bash
SA=<agent-service-account>
gcloud projects list --account=$SA
gcloud services api-keys list --project=<p> --account=$SA
```

- **Always pass `--account` explicitly.** The operator's default stays
  `operator@example.com`; an agent that changes the global default surprises them in
  their own terminal.
- Key: `~/.config/gcloud/agent-gcp-sa.json` (mode 600), also in bws as
  `GCP_AGENT_SA_KEY`.
- Roles, all at the organization: `roles/viewer`,
  `roles/serviceusage.serviceUsageConsumer`, `roles/serviceusage.apiKeysAdmin`.
- Revoke everything:
  `gcloud iam service-accounts delete $SA --project=example-agent-ops`.
- Proven 2026-09-12 by creating an API key, confirming its uid, and deleting it with
  no human credential in the loop.

Two traps that cost time:

- There is **no `roles/apikeys.admin`** — the real role is
  `roles/serviceusage.apiKeysAdmin` (API keys live under Service Usage). The wrong name
  fails with `Role X is not supported for this resource`, which reads like a *scope*
  problem, so you go hunting for the right resource level instead of the right name.
  Find roles with `gcloud iam roles list --filter="name~apiKeys"`.
- Monitoring/Billing REST calls bill against the SA's home project, which has no
  billing. Pass `-H "x-goog-user-project: <target-project>"` or they fail with
  "requires billing to be enabled" naming a project you did not query.

**bws is not broken if you see `Missing access token`.** The token lives at
`~/.config/bws/token`; raw `bws` reads only `$BWS_ACCESS_TOKEN` or `-t`, and the repo
tooling (`vault-pass.sh`, `scripts/secrets.sh`) exports it for you. In an agent script:
`BWS_ACCESS_TOKEN="$(cat ~/.config/bws/token)"; export BWS_ACCESS_TOKEN`.

### Cloudflare: bws plus curl, read-only token for looking

Check the account's credential registry and Cloudflare runbook before declaring
credentials unavailable. An empty environment or `wrangler whoami` tests ambient
state, while a secrets helper may resolve credentials on demand.
The secrets runbook keeps credentials out of ambient state on purpose. A
2026-10-04 vet concluded "no credential" from exactly that check and was wrong
(`docs/vets/2026-10-04-cloudflare-cli-harness-vet.md`, §8).

- **Reads use `CLOUDFLARE_READONLY_TOKEN`.** It holds Zone, Zone Settings, DNS,
  Zone WAF and Workers Routes Read on all zones, and Workers Scripts and Workers
  R2 Storage Read on all accounts. It cannot write. It does not cover account
  rulesets (bulk redirects), lists, analytics or `GET /user`. R2 Storage Read
  also reads objects.
- **Export only that one value for the task.** Never wrap an agent in `bws run` or
  `secrets.sh run`, which inject every secret in the project. In a worktree
  session, run it from a script file (`bash file.sh`), because inline the shape
  guard can refuse the nested `$( )`. It was verified as a script file:

  ```sh
  set +x
  BWS_ACCESS_TOKEN="$(cat ~/.config/bws/token)"; export BWS_ACCESS_TOKEN
  CF_RO="$(bws --color no secret list "$(cat ~/.config/bws/sb-project-id)" -o json \
    | jq -r '.[] | select(.key == "CLOUDFLARE_READONLY_TOKEN") | .value')"
  unset BWS_ACCESS_TOKEN
  if [ -n "$CF_RO" ]; then
    printf 'header = "Authorization: Bearer %s"\n' "$CF_RO" \
      | curl -sS --config - "https://api.cloudflare.com/client/v4/zones" | jq -r '.result[].name'
  else
    echo "CLOUDFLARE_READONLY_TOKEN lookup came back empty" >&2
  fi
  ```

  `set +x` comes first because a traced run (`bash -x file.sh`) would otherwise
  echo both secrets as they are assigned. `--color no` is required. Agent
  shells here export `FORCE_COLOR`, which makes bws 2.1.0 color its JSON even
  into a pipe; jq then fails and the variable comes back empty. `unset` keeps
  the Bitwarden access token out of everything launched after the lookup.
  `printf` is a builtin, so the token never reaches curl's argv.
- **Use curl against the API, not the `cf` CLI.** Measured 2026-10-04, 12 tasks
  run twice with each tool (48 runs): curl was correct 24/24 and `cf` 20/24.
  On the 10 tasks `cf` has a command for, both were 20/20, and curl took a
  median of 2 turns to `cf`'s 5 at about half the cost ($1.21 against $2.35
  for 20 runs each). `cf` has no command for Workers routes or custom domains.
- **Writes, and any token mint or delete, wait for the operator.** Minting or
  deleting a token is a credential change and a write changes production, so
  ask first (`CLAUDE.md`, "How to work"). With a go, mint one narrow token,
  use it, and delete it, as the runbook's "Reachable privilege, demonstrated"
  section shows.
- **Traps:**
  - Manage tokens at `/user/tokens` with `CLOUDFLARE_MANAGER_TOKEN`. For that
    token, `/accounts/{id}/tokens` answers Unauthorized, which twice led
    sessions to conclude, wrongly, that a human had to mint.
  - `/user/tokens/verify` works only for user-owned tokens. An account-owned
    token answers `Invalid API Token` there; check it at
    `/accounts/{account_id}/tokens/verify` instead.
  - A minted value is shown once. Store it before using it
    (`scripts/secrets.sh seed KEY` reads the value on stdin), and revoke the
    token if the store fails. Two minted values have been lost already.
  - A fresh token answers 401 for about 10 seconds. Retry before calling it dead.
  - `/zones` and `/accounts` return 200 with an empty list for a token that
    cannot see them. Count rows; do not read the status code.
  - Never print a value. That includes `${v:-…}`, which expands to the value
    when it is set; the 2026-08-08 purge-token leak came from exactly that.
  - The dashboard name "StartupBros Terraform" belongs to the Workers deploy
    token `CLOUDFLARE_API_TOKEN`, not to `CLOUDFLARE_TERRAFORM_TOKEN`.

## Verified Gemini 4 Ultra packets (`deep-think`)

`deep-think` (`bin/deep-think`, `bin/deep_think.py`, `bin/deep_think_cdp.mjs`) drives the signed-in Gemini 4 Ultra web UI directly via native Chrome DevTools Protocol (CDP, Node >= 22, zero npm dependencies) for source-linked research and counter-analysis packets without silent downgrade or API fallback:

- `deep-think check [--remote-chrome 127.0.0.1:9223] --json` verifies Node >= 22 (native `WebSocket` + `fetch`), `bin/deep_think_cdp.mjs`, and loopback Chrome CDP reachability (`/json/version`).
- `deep-think run --prompt "..." [--source FILE]... [--model carbon|neon|hydrogen] [--thinking high|medium|low] [--account-index N] [--no-temporary] [--title "..."] [--project NAME] [--out-dir DIR] [--remote-chrome 127.0.0.1:9223] [--timeout 900] [--json]` hashes every UTF-8 `--source` file (SHA-256 + git commit/dirty state), inlines sources directly into the text prompt, acquires an exclusive per-endpoint `flock`, opens and always closes its own dedicated Chrome tab (`Target.createTarget` / `Target.closeTarget`), auto-discovers the signed-in Ultra `/u/N/app` session, enables Temporary Chat by default (`--no-temporary` to persist), and selects plus independently re-verifies both model and thinking level (`aria-label` + `aria-checked="true"`) before submitting.
- Sign-in redirects, non-Ultra tiers, missing UI controls, or unreachable CDP exit `4` (`state: "blocked"`); model/thinking downgrades or unverified DOM responses exit `6` (`state: "failed"`); lock contention exits `5` (`busy`).
- Completed runs write `packet.md`, `answer.md`, `cdp.log`, and `receipt.json` (with `billing_surface: "google_ai_ultra_web"`, `verified_mode_dom: true`, and `release_status: "private_capture"`, strictly separate from any public release ledger) under `.claude/deliverables/deep-think/<run-id>/`.

## Install mechanics

Every deployed copy is a **symlink**, so edits to the versioned source take
effect immediately — no re-install step. `./setup` links each wrapper that
`lib/manifest.sh`'s `DATA_CLIS` names (`bin/gsc`, `bin/dfs`,
`bin/exa-cli`, `bin/firecrawl-cli`, `bin/ga4`,
`bin/discord-cli`, `bin/resend-cli`, `bin/stripe-api`, `bin/posthog-api`, `bin/supabase-api`, `bin/fal-api`, `bin/vastai`, `bin/vast-ssh`, `bin/compute-pool`, `bin/deep-think`) into `~/.local/bin/` as a direct symlink into the checkout.
A path there that already holds something else (a `vastai` of your own, a link
into another copy) is left alone and named in setup's `commands` row, and that
wrapper still runs as `~/.claude/bin/<name>`; `./setup --check` names any not yet
linked. `install_manifest_links` in `lib/link.sh` can link the same list on the maintainer's machines, through
`DOTFILES_LINKS` rows built from `DATA_CLIS`. Separately, `./setup` links the
whole `bin` directory to `~/.claude/bin` (not on PATH), so `gsc.py`, `ga4.py`, `discord_cli.py`, `resend_cli.py`, `stripe_api.py`, `posthog_api.py`, `supabase_api.py`, `fal_api.py`, `dfs.py`, and `exa.py` resolve
back into the checkout the same way. `resend-cli` additionally needs the
pinned vendor prefix from `scripts/resend-cli-install.sh install`
(see "Resend" above); the wrapper's `--where` says whether it is converged.

`gsc` needs a venv (local and disposable): `/hov-setup` offers to build it, or run
`bash plugins/hov-stack/skills/hov-setup/scripts/venv-install.sh gsc`, which installs the pinned
google-api-python-client and google-auth (`ga4` uses the same venv).
`dfs`, `exa-cli`, and `firecrawl-cli` are stdlib-only (HTTP Basic, an `x-api-key`
header, and a subprocess of the vendor CLI respectively), so none has a venv to rot.

`vastai` needs a venv as well: `/hov-setup` offers it, or `bash plugins/hov-stack/skills/hov-setup/scripts/venv-install.sh vastai`;
by hand, `uv venv ~/.local/share/vastai-cli/venv --python 3.12`
then `uv pip install --python ~/.local/share/vastai-cli/venv/bin/python vastai==1.8.3`
(the wrapper prints both on exit 3; `VASTAI_VENV` relocates it). The vendor
binary stays off PATH on purpose: only the wrapper's name is in the
`settings.json` allow list, and the vendor's `update` and `install.sh` paths are
never used. To roll back, drop `vastai` and `vast-ssh` from `DATA_CLIS` and
the two allow entries, delete the two links in `~/.local/bin` (setup never
removes one), and remove the venv directory; the API key and the ssh key are deleted
in the vast.ai console, since the agent key cannot delete keys.

To roll back `firecrawl-cli`, drop it from `DATA_CLIS` and delete
`~/.local/bin/firecrawl-cli`. Rollback is complete when
`firecrawl-cli --version` reports command-not-found and both audit scripts read
dormant for it. Orphaned ledger reservations expire by their
lifetime and need no cleanup.
