# hov-stack

I'm [Will Mitchell](https://x.com/startupbros). I'm not the president of YC and I'm not on the React core team. I'm a marketer who has been vibe coding full time for almost four years, building solo on Windows. **hov-stack is my answer.** This is the Claude Code harness I work in every day, not a copy of it. My Codex and Pi setups load skills from it too.

Fork it. Improve it. Make it yours.

**Receipts, not adjectives:**

<!-- Screenshots return when the PNGs land in docs/images/ (none are in the repo yet):
     ![Skill usage across 20,610 Claude Code sessions](docs/images/skill-usage.png)
     ![30 agents running in the Claude Code agents view during a live workshop](docs/images/agents-view.png)
-->

In the 60 days to 2026-10-19: 4,302 pull requests merged across 17 repos. Everything that got there is in this repo: the rules, the guards, the permission lists, the skills.

<!-- ![GitHub contributions, 2026](docs/images/github-2026.png) -->

**What nobody else publishes:** the permission lists. Hundreds of allow, ask and deny entries, grown from refusals through `/denial-triage`, plus the hooks that run before a tool call lands. The other public stacks hand you skills; this one hands you the part that decides what an agent may run.

## Who this is for

- **Non-technical builders** who want a working setup without learning any of it. Paste the sentence below and you are done.
- **Solo operators** running several businesses on one machine. The guards and the permission lists exist so parallel agents stop colliding.
- **Claude Code users with a setup already** who want to cherry-pick the guards, the rules file, or the memory workflow.

## Install, about a minute

Builders:

```bash
git clone --depth 1 https://github.com/StartupBros-com/hov-stack ~/hov-stack && cd ~/hov-stack && ./setup
```

Everyone else, open Claude Code anywhere and paste:

> Set me up from https://github.com/StartupBros-com/hov-stack. Read its README and HARNESS.md first, run its setup, apply what fits this machine, and tell me what you skipped and why.

`./setup` needs git and node. Its plugin steps also need Claude Code 2.1.295 or later, which `hov-guard`, the guard against destructive commands, runs on. It symlinks this repo into `~/.claude`, so the checkout has to stay where you cloned it. It keeps your existing memory and secrets where they are, and moves anything it replaces to `~/.hov-stack-backups/`. It also links the data commands in `bin/` (`gsc`, `dfs`, `stripe-api` and ten more, which the `data-source-clis` skill teaches agents to call) into `~/.local/bin`, so they run by name; a path there that already holds something of yours is left alone and named, and hov-stack's copy still runs as `~/.claude/bin/<name>`. It links `papercut`, `recall`, `open-deliverable` and `hov-advise`, the helper commands the harness tells agents to run by name, the same way (the `helpers` row). Once `~/.local/bin` is on PATH, `rules/hov-stack-tools.md` gets one line naming the data commands that run hov-stack's copy, so agents reach for them before an MCP server. A `settings.json` setup creates comes with a record of that seed (`.hov-stack/setup-settings-base.json` in the config dir), and every later run but `--check` merges the template's changes into it: it lists each one, copies the old file to `~/.hov-stack-backups/` first, keeps a setting you and the template both changed as yours, and puts back any deny rule of the template's you took out. Delete the record and setup leaves that file alone. If you already have a `settings.json` setup has no record of creating, it is left alone and the seed lands next to it as `settings.hov-stack.json`, unless it is setup's own seed from a run before dcg was installed and nothing but Claude Code's plugin entries has changed it: then it is backed up and seeded again with dcg's hook, keeping those plugin entries. `./setup --adopt` shows how setup would merge the template's changes into such a file, against the nearest of the seeds setup writes at each revision in this checkout's git history (a `git clone --depth 1` is deepened first, which uses the network), and `./setup --adopt --yes` makes that merge and keeps the record; it leaves the file alone when the checkout has no git history or the file does not look like a seed setup wrote. Your own settings, `CLAUDE.md` additions and environment variables go in the private overlay (below), which setup reads and never writes. It then adds the `hov` marketplace, and installs the default plugins (`papercut`, `skill-tuner`, `memory-dream`, `design-rails`, `hov-guard`). With Antigravity CLI (`agy`) on PATH, `hov-guard` goes in there too, and approves for you the commands it has nothing against ([how to keep agy asking](agy/README.md#guarded-autonomy-seed)); `hov-omp` loads it from Claude Code's plugins; in Codex you [install it yourself](https://github.com/StartupBros-com/hov-guard#install). `./setup --dcg` adds `dcg`, a third-party guard, beside it: that shows dcg's licence first, checks its checksum and signature, and needs `minisign` (`brew install minisign`, or `mise use -g minisign`). An install that has dcg already keeps it. When `settings.json` is setup's own seed or one it has a record of creating, it also turns on auto-update for `hov`, so those plugins get new versions by themselves; in a `settings.json` you already had, it only reports whether auto-update is on, and `/hov-setup` asks before turning it on. Last, it writes `rules/hov-stack-tools.md` in the config dir: a line telling Claude when to use each of `gh`, `ast-grep`, `codex` and `hov-search` that is installed and whose program is on PATH, so Claude is never told to use a tool you lack. `./setup --update` and `/hov-setup` rewrite it, and so does the `./setup --sync` that runs after a merge and at session start, when `claude` is on PATH, so a merged change to one of those lines reaches the next session. It is removed when none of them is installed. A file of yours at that path, or a symlink, is left alone; into a `rules/` that is a symlink setup writes nothing, and names the files whose lines to add there. A step that cannot run (offline, no `claude` yet) is reported with the command to run later, and `./setup --check` shows what is in place without changing anything. `tests/repo/setup.test.sh` checks these promises on every pull request and every push to main, against a stand-in `claude` and a stubbed download, and `dcg/tests/install-test.sh` checks that a tampered archive or a signature from another key installs nothing.

Setup ends by saying, in plain words, what it put in place. Then open a new Claude Code session, which loads the rules and safety checks setup just linked, and type `/hov-setup`, setup's second stage. Some plugins need what a script cannot do for you: a login, a sudo or Windows prompt, or a paid plan. They are `sign-it`, `wsl-cdp`, `product-video` and `token-eater`. For each one, `/hov-setup` says what it does for you, what it costs, what you would have to do yourself, and whether it recommends it. It installs the ones you pick, asks you to type `/reload-plugins` once so nothing restarts, and does every step it can itself; you only type logins and passwords, each into that service's own prompt and never into the chat. Each plugin ends with a check the session runs. It also offers the tuning plugins below, which need no setup, and the plugins and programs from other publishers listed under [More that `/hov-setup` offers](#more-that-hov-setup-offers), and finishes with a short tour of everything setup installed.

To see later whether everything setup put in place is still there, run `./setup --check` in the checkout. It changes nothing. It prints one row per setup step, names the fix for any step not in place, and exits 1 if one is not. For the plugins and programs `/hov-setup` offers, type `/hov-setup` again: it offers what is not installed, and asks whether to check what is.

## Only the skills

To try the skills without cloning anything or changing your setup, type this in Claude Code:

```text
/plugin marketplace add StartupBros-com/hov-stack
/plugin install hov-stack@hov
```

They run as `/hov-stack:<name>`, for example `/hov-stack:interface-review`. You don't get the guards, the rules, the data commands or the helper scripts, so the skills that call one of those only partly work. Use this or `./setup`, not both, or every skill is listed twice.

## Updating

`./setup --enable-units` installs user units and reconciles role timers; `./setup --root` runs the role's privileged setup steps.

Run `./setup --update` in the checkout. It fast-forwards the checkout to the latest `main`, runs the new copy of setup, and then updates what setup and `/hov-setup` installed:

- `dcg`, where it is installed, to the version the checkout now names (never to an older one).
- The `hov` plugins, and the other publishers' plugins `/hov-setup` offers that you installed.
- `gh`, `uv` and `jsm`, where `/hov-setup` installed them, to the versions the checkout now names. Each new copy has to match its checksum and start before it replaces the old one, and an update that fails part way puts the old one back.
- `ast-grep`, where uv installed it, to the newest release, and `synthetic-panel` from an older release to the one this checkout names. That includes a copy you installed with uv yourself. To keep `ast-grep` at one version, install it as `uv tool install ast-grep-cli==<version>`.
- `settings.json`, where setup has a record of creating it: the template's changes are merged in and listed, with a copy of the old file in `~/.hov-stack-backups/`.

It leaves alone a `settings.json` setup has no record of creating, anything you installed some other way, a program that changed since `/hov-setup` installed it (jsm updates itself), and a checkout with commits or changes of yours that a fast-forward would lose, and says what it left and why. Plugin updates reach sessions started after it. Claude Code updates itself, and `jsm upgrade` updates the jeffreys-skills skills: setup prints that line rather than running it, since those skills come from your own subscription.

### What changed?

`./setup --update` compares the plugin versions Claude Code reports before and after the update. With Python 3.9+ and local marketplace history, it shows the first highlight and all upgrade instructions for each version you crossed. The first command below shows all highlights. `--sync` moves the checkout, not your installed plugins.

From the checkout, use these read-only commands to look back. Add `--json` to any of them for an agent.

```sh
# Upgrade instructions between two installed versions
python3 -IB scripts/plugin-upgrades.py hov-stack 0.4.0 0.5.0
# Engineering history between two checkout revisions (replace OLD and NEW)
python3 -IB scripts/plugin-delivery-report.py --history OLD NEW
# Only changes between the two revisions selected by one plugin's marketplace card
python3 -IB scripts/plugin-delivery-report.py --history OLD NEW --plugin hov-stack
```

Missing history is reported rather than treated as proof that no action is needed. For changes still waiting for a release, see [Trace delivery](docs/release/plugin-release-recipe.md#trace-delivery).

### Staying current without typing it

On an install whose `settings.json` setup has a record of creating, hov-stack keeps itself current: a new Claude Code session starts `./setup --sync` in the background about once a day. It fetches, fast-forwards the checkout, links any new files, and merges the template into `settings.json`, under one lock, so a hook's file and the line that registers it arrive together. It moves the checkout only when it could also merge `settings.json`, and it says what it did at the start of your next session, once. `./setup --sync --no-pull` merges without pulling (for a checkout you moved by hand), and `HOV_UPDATE=notice` only reports how far behind the checkout is. `HOV_UPDATE=off` stops the background pull; the merge into a template you pulled yourself still runs. An install with no record of setup creating its `settings.json` is never moved or merged by itself: a session start tells you, at most once a day, to run `./setup --adopt` to see the merge and `./setup --adopt --yes` to make it.

## Quick start

1. Run `./setup`
2. Run `claude agents` in any repo. That is the agents view, and it is how 90% of my Claude Code use happens.
3. Ask an agent to push to main. Watch `git-guard` refuse it and name the branch-and-pull-request route. The refusal comes from a hook, not a model call.
4. After a day of work, run `/denial-triage`. It turns the calls the guards refused into permission fixes, each behind its own approval, so the prompts get rarer every week.
5. Run `/memory-dream:dream` on your busiest project. `memory-dream` is one of the default plugins.
6. Stop there. You'll know if this is for you.

## What's here

- `CLAUDE.md`, the global rules file every session and subagent loads, and `HARNESS.md` with the detail docs in `harness/` explaining the decisions behind it
- `hooks/`: the hook scripts that `settings.json` registers. Most run before a tool call (`git-guard`, `settings-guard`, `loop-guard`, `runner-guard`, `peer-loop-guard` and the rest), and `dcg` runs beside them when it is installed. The hov-guard plugin registers the guard against destructive commands. The papercut plugin registers its own on top: failure capture, the Read ceiling guard and the StructuredOutput unwrap. The hook suite is in `hooks/tests/`.
- `settings.json`: the allow / ask / deny lists I run under bypass-permissions mode
- `bin/accounts/` makes `gws`, `gcloud` and `aws` in Claude Code tool shells name the other signed-in accounts when the default one finds nothing or is refused, and adds `gws --account` and `gws auth list`. See [the account stand-ins](harness/multi-account-standins.md).
- `plugins/hov-stack/skills/` (also reachable as `skills/`): the skills, most of them slash-command only so they never cost tokens until called, plus patches to third-party skills in `skills-patches/` (papers, de-slopify's fact-check scripts, and security-audit-for-saas's lockfile-history, worm-sweep and EOL-check scripts), each with a note of its upstream
- `skills-stack/`: more slash-command skills (big-picture, pickup) that run this repo's scripts, so `./setup` links them and the plugin does not include them
- `harnesses/codex/skills/`: Codex-only skills, installed by `scripts/skills-localize.sh`.
- `windows/`: the Windows side of a WSL2 machine (the WezTerm config, the Windows Terminal config in `windows-terminal.json`, and the vast.ai hops for native Windows shells)
- `sync.sh` deploys role-specific systemd units and the managed deny floor; `./setup` runs it during its role phase. Standalone systemd units are documented, with copy-and-enable commands, in `systemd/README.md`.

## The plugins

This repository is the `hov` marketplace, and `./setup` adds it. To add it by hand, in Claude Code: `/plugin marketplace add StartupBros-com/hov-stack`, then `/plugin install <name>@hov`. Claude Code leaves auto-update off for a third-party marketplace, so `./setup` turns it on for `hov` in the `settings.json` it seeds, and `/hov-setup` offers to in yours. By hand: open `/plugin`, select **Marketplaces**, choose `hov` and select **Enable auto-update**. To turn it off, set `autoUpdate` to `false` under `extraKnownMarketplaces.hov` in `settings.json`; that setting wins over the `/plugin` switch. With it on, Claude Code fetches new versions in the background, and sessions started after that use them.

The `pro-gate` review plugin was retired on 2026-12-21. If you installed it, see [how to remove what it left on your machine](https://github.com/StartupBros-com/pro-gate#removing-it).

### Installed by `./setup`

- `papercut`: logs tool failures from a hook, leaving out the ones that say nothing (an interrupt, a bare exit code, a failing `grep`, `diff` or `test`), ranks them by how many distinct sessions hit each, and carries one family at a time into a tracked work item whose verification refuses to call it fixed on silence alone.
- `skill-tuner`: tells whether a change to a `SKILL.md`, `AGENTS.md` or `CLAUDE.md` worked, by paired comparison with a confidence interval. `/skill-tuner:tune` fixes what at least two of three independent skeptics confirm and checks the description still routes.
- `memory-dream`: the sleep cycle for Claude Code's auto-memory. `/memory-dream:dream` finds superseded, stale and oversized notes and drafts the fixes, and you approve each change before anything is written. `/memory-dream:eval` measures whether recall improved.
- `design-rails`: keeps agents on your design system. It checks whether one exists and is enforced, derives a `DESIGN.md` under `design/` from the code you already have, and sets drift budgets that CI holds, so a count can fall but not rise unless you raise it with `--bump`. It writes under `design/`, in your agent instructions and in the CI file that holds the budgets, and leaves your application code alone unless you order a migration.
- `hov-guard`: refuses the few commands nothing can bring back, such as deleting your home folder, a server, or a database when the agent types the command. Small files git does not hold, such as `.env`, are copied as you work in a project, and if one is deleted or mostly wiped the agent is told how to restore it. One program for Linux, macOS and WSL, with nothing else to install, and for Claude Code on Windows with [Git for Windows](https://git-scm.com/downloads/win). It works in Codex, omp and Antigravity CLI too, [each with its own install line](https://github.com/StartupBros-com/hov-guard#install); `./setup` puts it in Codex and Antigravity CLI where it finds them, and you approve it once in Codex. [We scored it against DCG](https://houseofvibe.ai/blog/hov-guard-vs-dcg?utm_source=github&utm_medium=repo&utm_campaign=hov-stack): it saved about as much and stopped far fewer ordinary commands, and the note lists what you would give up. `./setup` leaves the plugin out where `HOV_GUARD_COMMANDS=on` runs this repo's own copy of the guard.

### Set up through `/hov-setup`

- `sign-it`: `/sign-it` finds a document's signature line, stamps your stored signature, adds today's date where the document has a date line, and writes `<file>-signed.pdf`. It refuses to guess a missing or ambiguous line and never draws a signature for you.
- `wsl-cdp`: lets Claude Code in WSL2 drive your logged-in Windows browser (Chrome, Edge or Brave) over the Chrome DevTools Protocol. Its setup has one elevated Windows step, and the agent's browser profile keeps sessions, never passwords.
- `product-video`: records a product tour in a real, logged-in browser and renders a checked MP4.
- `token-eater`: puts expiring AI credit to work on maintenance your repos need. Your session picks jobs across your most active repos, cheap Grok sessions do them through hov-router in push-disabled copies, and your session freezes a check for each job before work starts, judges each result against it and opens a pull request for what passes. It merges one itself only where your instructions or the repo's say a session merges its own. Workers run the repo's code unsandboxed and send its source to xAI, and looking for jobs spends credit too. Without hov-router it runs the earlier flow: a service you're signed in to, a consent prompt on first run, a draft pull request, and reviews that need Every's compound-engineering plugin (`/plugin marketplace add EveryInc/compound-engineering-plugin`, then `/plugin install compound-engineering`).

### Offered by `/hov-setup`, with nothing to set up

- `harness-vet`: an adoption gate that vets a skill, plugin, MCP server or repo against your own harness, reading it the way an adversary would.
- `rent-check`: audits what `CLAUDE.md` and always-on skills cost per prompt, judges which rules earn their tokens against your repo as it is now, and proposes demotions for the ones that do not. It can also measure a rule by running tasks with and without it, if you ask.
- `harness-optimizer`: investigates recurring problems in your Claude Code setup across six evidence lanes, then has independent agents challenge its diagnosis, proposed changes and reported outcome. It runs only when you invoke it.

### Installed by hand

Neither `./setup` nor `/hov-setup` installs these; add one with `/plugin install <name>@hov`.

- `hov`: a mailbox between your agent sessions. One Claude Code session sends with `/hov:hov`, and the other gets the mail at its next prompt or tool call, framed as untrusted peer text; a session that skips permission prompts gets only the sender and the count. On Linux, WSL and macOS, a session idle at its prompt is woken when direct mail arrives: the woken turn starts from the count and the senders, never a message body, runs under that session's own permissions, and each idle session keeps one small Python watcher for it. It needs Python 3.9 or later with an SQLite that has FTS5. Reaching Codex or another machine takes extra setup, which `plugins/hov/README.md` describes.
- `git-guard`: refuses a git command that is hard to take back (a commit or push on main, a force push, a hard reset, a clean that takes your `.env`) and names the safer one, so the agent carries on. If you ran `./setup` you already have this guard, so leave the plugin out.
- `hov-recall`: after Claude Code compacts a long session, your agent looks up the exact details the summary dropped in that session's own transcript, instead of guessing. If you ran `./setup` you already have this, so leave the plugin out.
- `skill-refresh`: edit a skill, and the chats that are already using it get the changed lines instead of following the old version. If you ran `./setup` and it wrote your `settings.json`, you already have this, so leave the plugin out.

## More that `/hov-setup` offers

Most of these are not part of this repository: `gsc`, `ga4` and `vastai` are its own commands, which `./setup` links, and `/hov-setup` builds the Python environment each one runs from. `/hov-setup` offers each one with its publisher, cost and what it needs, installs only the ones you pick, and gets each working in the same session. Plugins come from their publishers' own marketplaces, which it adds after a yes. Programs go into `~/.local/bin` without sudo: `gh`, `uv` and `jsm` are release binaries checked against a SHA-256 written in `install-release.sh`, `hov-search` builds from this checkout through `scripts/install-hov-search.sh`, `wacli` has its own installer that checks its one release the same way, and `synthetic-panel` and `ast-grep` install through uv. `vercel` installs with `pnpm add -g vercel` into pnpm's global folder, which `/hov-setup` offers to point at `~/.local/bin`. The Python environments for `gsc`, `ga4` and `vastai` go into `~/.local/share` through uv, with the package versions `venv-install.sh` names. The `tools-auto-update` timer upgrades everything else in them daily through `venv-update.sh`, under a release-age floor and with a smoke check and rollback; the named versions themselves move only when a Renovate bump changes `venv-install.sh`, and rerunning `venv-install.sh`, as each one's `/hov-setup` section says, brings a venv to them.

- `last30days` (Matt Van Horn): a plugin that researches what people said about a topic in the last 30 days on Reddit, X, YouTube, Hacker News, GitHub and the web. Most sources are free; TikTok and Instagram go through ScrapeCreators, free for 10,000 calls and then paid. It needs Python 3.12 or later, which `/hov-setup` can add with uv.
- `synthetic-panel` (StartupBros): shows how a simulated customer panel reacts to headlines, offers or product ideas, so you can fix objections. On 98 published email tests, its ranking picked the winner no better than a coin flip. It runs locally with no account. On Linux it installs the CPU build of PyTorch (about 1.3 GB, against about 5.6 GB for the default CUDA build), and its skill is fetched at a fixed commit.
- `wacli` (OpenClaw): free, open source WhatsApp message reads and search through a linked device, with a local message copy. Linux on Intel or AMD only; not made or approved by WhatsApp or Meta.
- `gsc` (hov-stack): Google Search Console reads (searches, clicks, positions, indexing and sitemaps) through a Google service account you create; its Python environment is about 140 MB.
- `ga4` (hov-stack): Google Analytics 4 reports and property settings, through the same service account and Python environment as `gsc`.
- `gh` (GitHub): the GitHub CLI, which token-eater needs. The login runs in the browser through `gh auth login --web`.
- `vercel` (Vercel): Vercel's free program for projects, deployments, logs and settings, and deploying when asked. Installs through pnpm (about 60 MB download, 400 MB on disk), and you sign in through your browser.
- `ast-grep` (Herrington Darkholme): structural code search and rewrite. Once it is installed and on PATH, `rules/hov-stack-tools.md` tells agents to prefer it over line-based grep.
- `vastai` (hov-stack): rents vast.ai GPU computers by the hour, through vast.ai's own program and your API key, in a Python environment of about 150 MB. Renting bills your vast.ai account, which tops itself up with no spending limit.
- `compound-engineering` (Every): Every's plan, build, review and learn loop, which token-eater's reviews use. MIT.
- `codex` (OpenAI): OpenAI's plugin for handing tasks and reviews to Codex. It needs a ChatGPT plan with Codex or OpenAI credits, and its stop-time review gate stays off unless you turn it on.
- `skill-creator` (Anthropic): Anthropic's skill for writing, testing and tuning your own skills.
- `hov-search` (hov-stack): searches past coding-agent sessions on this machine with hybrid Tantivy lexical + vector retrieval; built from `tools/hov-search` via `scripts/install-hov-search.sh`, which needs Rust.
- `jeffreys-skills` (Jeffrey Emanuel): a paid skill library ($20 a month or $216 a year, no trial) and its manager, `jsm`. This repository never redistributes those skills: `/hov-setup` installs `jsm`, the login runs in the browser through `jsm login --remote`, and you choose which skills to install.

## Optional: hov-stack on omp

[omp](https://github.com/can1357/oh-my-pi) (Oh My Pi, MIT) is an open-source coding agent. With omp installed, `./setup` lets it read the same rules, skills, plugins and guards as Claude Code, and `hov-omp` starts it on two model lanes: the Google AI Ultra pool and HoV Router's non-Claude lanes. Set `HOV_DEFAULT_HARNESS=omp` in your private overlay env file (`~/.config/hov-stack/env`) to make `hov launch`, WezTerm's default agent entry, and `session-handoff.py` start omp by default (unset restores Claude Code). Install, sign-in and lane setup are in [omp/README.md](omp/README.md).

## Optional first-push comment check

`./setup` installs the checker but leaves it off by default. To preview what it would send, run `python3 scripts/comment-check.py --extract-only -C . --base origin/main` from this checkout (replace `.` with the repository to check and choose its base ref). This reads the committed branch diff and makes no model call.

To enable it for Claude Code's Bash tool, add this entry to your overlay's `settings.json` (normally `~/.config/hov-stack/settings.json`). Append the group to any existing `PreToolUse` list; do not replace other hooks or add a second copy if the checker is already registered. Leave `$HOME/.claude` as written: setup renders both paths for your config directory.

```json
{
  "hooks": {
    "PreToolUse": [{
      "matcher": "Bash",
      "hooks": [{
        "type": "command",
        "timeout": 180,
        "command": "[ ! -x \"$HOME/.claude/scripts/comment-check-hook.sh\" ] || exec \"$HOME/.claude/scripts/comment-check-hook.sh\""
      }]
    }]
  }
}
```

Run `./setup` and start a new Claude Code session. If setup doesn't manage your settings, it writes `settings.hov-stack.json` beside them instead; copy the rendered entry into your settings to activate it.

Before the first push of a feature branch (no local `origin/<branch>` ref yet), the checker uses Git, Python 3 and an authenticated `claude` CLI. It sends added comments, file paths and nearby code to Haiku by default (`COMMENT_CHECK_MODEL` overrides it). It skips tool directives and the text a shell script writes through a heredoc, and checks at most 200 comment units, in batches of 40: zero to five model calls, each with a $0.50 budget, not a flat charge per push. The calls have no tools, MCP servers or saved session.

A banner or separator comment that carries rule characters (a run such as `-----` or `=====`) can hold the push **once**. Restatements, commented-out code and a banner with no rule characters, such as a numbered section comment, are still labelled and counted in the log, but since #977 they neither hold a push nor reach the session. The added comments are read against the remote default branch the branch left: of each remote's HEAD, `main` and `master`, the one nearest to the branch. Review the flags and push again; the checker never edits files or requires you to delete a comment. Missing tools and failed model calls produce no flags; a successful batch can still flag comments if another batch fails. `gh` isn't needed for the first-push check, only for the older post-PR mode and PR-based outcome lookup.

Check metadata and flagged excerpts stay in `COMMENT_CHECK_STATE`, defaulting to `$XDG_STATE_HOME/comment-check` or `~/.local/state/comment-check`. A silent hook is not proof of a successful review: it may have skipped the call or failed open.

To disable it, remove only this entry from the overlay, rerun `./setup` and start a new session. If you installed the entry by hand, remove it from your settings too. To skip it without removing the registration, include `pre:bash:comment-check` in the comma-separated `HOOK_DISABLED` environment variable.

## Where your own skills go

Keep your own skills in one plugin folder: `<folder>/.claude-plugin/plugin.json`
and `<folder>/skills/<skill>/SKILL.md`. The manifest's `name` identifies the plugin.
Claude Code loads such a folder found in `~/.claude/skills/` in place, as
`<name>@skills-dir`. A new, edited or deleted skill takes effect at the next session
start, with no command.

With only the plugin installed, create the folder inside `~/.claude/skills` with
`claude plugin init <name>`, or link one kept in your own git repository there.

With a clone and `./setup`, list the folder's absolute path in the overlay's
`skill-plugins` (see `config/skill-plugins.example`). Setup links it as
`skills/<name>`. `./setup --check` reports a missing link, a skill in `skills/`
that shares a bare name with one of the folder's skills, a turned-off plugin,
and one Claude Code does not list. Setup refuses a name a hov-stack skill,
`@hov` plugin or mod already uses, since Claude Code would silently skip the folder.

Skills run as `/<skill>` or `/<name>:<skill>`. Which skill a shared bare name
runs is not established. `skillOverrides` in your settings does not reach plugin
skills. To keep the model from starting a skill on its own, put
`disable-model-invocation: true` in its SKILL.md frontmatter.

`scripts/skills-localize.sh` reads `codex-skills.txt` and `retired-skills.txt`
from the overlay too, each adding to this repository's. An overlay
`codex-skills.txt` name can come from a listed folder's `skills/`.

## What's not here

- My memory notes, secrets, and business-specific skills. Those live in a private sibling.
- The private overlay. Values the tree cannot carry live in `~/.config/hov-stack/` (or `$XDG_CONFIG_HOME/hov-stack/`, or `$HOV_STACK_OVERLAY`). `./setup` and `claude-env.sh` count only an absolute overlay path: a relative `$HOV_STACK_OVERLAY` is reported and read by nothing, and a relative `$XDG_CONFIG_HOME` is ignored. What runs by itself (the session-start merge, `./setup --sync`, `sync.sh apply-settings`) does not merge an overlay either variable points into a linked git worktree: `settings.json` is shared by every session, and that overlay is not merged yet. The scripts read:
  - `private-tokens`, the public-safety scan's fixed-string layer;
  - `foreign-units`, one externally owned unit stem per line, excluded from sync's undeclared-unit findings (blank lines and `#` comments ignored);
  - `checkout-sync`, absolute or `~/` paths of checkouts that run live from their default branch, one per line (`#` comments and blank lines ignored). The weekly `mcp-servers-update` run fast-forwards each one and runs `uv sync --locked` when it has a `uv.lock`, and skips, with a logged reason, one that is not a git checkout, is off its default branch, has tracked local changes or has a running process under it. `CHECKOUT_SYNC_DRY_RUN=1` previews that, fetching each listed checkout and reporting old -> new from its fetched upstream, with the exit status a real run would have and no merge, sync or MCP step (it needs no `HOV_MCP_EXPECTED_ORIGIN`);
  - `units`, optional `path<TAB>source[<TAB>on]` rows for private user units and drop-ins. Relative sources resolve against the real overlay directory; absolute sources are used as written. `./setup --enable-units` installs them and enables only timers marked `on`; plain `./setup` refreshes installed copies with backups without changing activation. `./setup --check` and `sync.sh check` report drift and refused rows, and `sync.sh push` never copies these units into this repository. [systemd/README.md](systemd/README.md) has the row rules;
  - `hosts.tsv`, this host's copy of the fleet's host-to-role table (`<hostname><TAB><workstation|satellite>` lines), which `lib/profile.sh` reads when the tree carries none. The `workstation` row is the one host allowed to push canonical state, so the operator writes it, and `sync.sh check` reports a host whose live tree has no roster;
  - `hygiene-posture`, the hygiene timers this host runs and their settings (deletion on, schedule), one `<unit-stem> [KEY=value]` per line; `./setup --enable-units` applies it and `sync.sh check` reports drift (`systemd/README.md`);
  - `memory-filename-allowlist.txt`, the memory audit's reviewed-name list (the tracked copy has no entries);
  - `ga4-properties.json`, `posthog-projects.json`, `resend-bws-bindings.json`, `stripe-accounts.json`, `supabase-projects.json` and `migration-targets.json`, whose shapes `config/*.example.json` show;
  - `vastai-bws-bindings.json`, optional: it lets `vastai` read its key with one exact `bws secret get`, and without it `vastai` lists the bws project (shape in `config/vastai-bws-bindings.example.json`);
  - `compute-pool.json`, optional: the compute venues `compute-pool` shows, with each one's state, credit, expiry and missing steps; without it the command lists no venues (shape in `config/compute-pool.example.json`);
  - `repo-routes.json`, which replaces the tracked placeholder;
  - `discord-no-ask-channels`, optional: Discord channel IDs, one per line (`#` comments ignored), where `discord-cli send` and `edit` run without an approval prompt, for a private channel you use to review drafts. Without it every write asks; deletes and other API writes always ask;
  - `reclaim-sweep-keep`, paths `reclaim-sweep` never removes, one absolute glob per line (`systemd/README.md`). Without it there is no keep list; one that cannot be read or parsed makes the sweep refuse to plan or apply.

  Without one of the others, its consumer fails closed and names it. `./setup` also reads these, each optional, and does nothing without them:
  - `settings.json`, merged into the seed setup writes. Its keys win, its lists add to the template's without repeats, a `null` removes a key, and a hook of its that runs dcg is left out when dcg is not installed, as the template's is. It reaches a `settings.json` you already have only when setup has a record of creating it, through the merge, which never sets `model`, `statusLine`, `spinnerVerbs` or `feedbackSurveyState`; it never changes any other `settings.json`. One that gives a setting another kind of value than the template's, such as a string where the template has an object, gets no seed written, and the run exits 1.
  - `CLAUDE.md`, imported in every project by the `rules/hov-stack-overlay.md` setup writes in the config dir. Into a `rules/` that is a symlink setup writes nothing, and names the line to add there yourself.
  - `env`, `NAME=value` lines that `claude-env.sh` exports before each Bash call.
  - `commands`, optional `name<TAB>source` rows linking commands into `~/.local/bin`. Names contain letters, digits, dots, underscores or hyphens (not `.` or `..`); relative sources resolve against the real overlay directory and absolute sources are used as written. Blank lines and lines starting with `#` are skipped, CRLF is accepted, and malformed rows are reported by line number while other rows still apply.
  - `skill-plugins`, your plugin folders, as described in [Where your own skills go](#where-your-own-skills-go).

  `config/settings.example.json`, `config/CLAUDE.example.md` and `config/env.example` show each, and `./setup --check` names an import not yet written, out of step with the overlay or whose file is gone, an `env` that does not parse, and a `settings.json` setup would refuse.

  `scripts/skills-localize.sh` also reads `codex-skills.txt` and `retired-skills.txt`, as described in [Where your own skills go](#where-your-own-skills-go), and `skills-patches/`, laid out like this repository's. Each file there adds to this repository's patch for that skill and never replaces one: where both carry a file, this repository's applies and `skills-localize.sh check` reports a differing host copy. Setting `SKILLS_PATCHES_DIR` leaves the host's patches out; `SKILLS_HOST_PATCHES_DIR` names another directory, or none when it is empty.

  `sync.sh` reads `plugin-dirs`, plugin folders only this host loads (see `config/plugin-dirs.example`). It adds them after the tracked `CLAUDE_CODE_PLUGIN_DIRS` list when it writes `settings.json`, and `sync.sh check` names a line it left out. Without the file the list is the tracked one.
- A release train for the harness. It changes when my setup changes: `main` is its only version, `./setup --update` is the update, and no editions or support are owed. Each plugin carries its own version, which the `hov` marketplace serves.
- The private repo's test dispatcher. CI here runs the repository suites under `tests/repo/` (the fresh-HOME setup test, the layout and marketplace-collision check, the suite runner's own test), the hook tests, every unit suite `tests/run-claude-tests.sh` finds in the tree, a secrets scan (gitleaks) and the public-safety scan: `scripts/public-safety-scan.sh` fails on a home-directory path, a personal address, a private-network host or a private repository name anywhere in the tree, the skipped suites' sources included, and `.public-safety-allow` names each exception and why. `tests/claude-tests.skips` names the suites that cannot pass from this repo and why: they read the author's install manifest or install-smoke launcher, or need real Docker. The runner still runs the ones that need no Docker, each with the failure signature its log must match, and fails the day one of them passes, times out, or fails for a different reason, so the list cannot go stale quietly.
- A HoV Router gateway. `scripts/reclaim-sweep.py` assumes one (state under `~/.config/hov-router/`, database `hov-router.db`) and has nothing to read without it.

## Where it came from

- The two-hour walkthrough of this setup is the House of Vibe workshop "Steal My Whole Claude Code Setup" (Aug 5, 2026), at [House of Vibe](https://houseofvibe.ai/?utm_source=github&utm_medium=repo&utm_campaign=hov-stack).
- `dcg`, the third-party destructive-command guard `./setup` installed until December 2026, and still does with `--dcg`: https://github.com/Dicklesworthstone/destructive_command_guard (Jeffrey Emanuel's tool, released under the MIT License with an OpenAI/Anthropic rider; read its `LICENSE` before you install it).

MIT. Copyright (c) 2026 StartupBros LLC.

Related: [HoV Router](https://github.com/StartupBros-com/hov-router) lets Claude Code use several AI accounts from one place, and [synthetic-panel](https://github.com/StartupBros-com/synthetic-panel) shows how a synthetic customer panel reacts to marketing copy. Each works without hov-stack.

---

Built by [Will Mitchell](https://github.com/StartupBros) at [House of Vibe](https://houseofvibe.ai).
