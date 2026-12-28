# token-eater 🍔

Got AI credit that expires unused? token-eater puts it to work on maintenance your repos actually need.

Install it in Claude Code:

```text
/plugin install token-eater --marketplace StartupBros-com/hov-stack
```

With hov-router, `/token-eater` sends repo code to xAI for Grok to work on. Use `/token-eater manual` to choose a signed-in CLI instead. That sends code to the provider you pick. Both modes use credits.

## What a run does

1. **Your session picks the work.** It looks at the repos you've pushed to most recently and sends a cheap scout session into a fresh copy of each, told to read and not edit, with pushing disabled. A scout that has used most of its budget or time is told to stop exploring and answer with the jobs it has, so a long scout still returns them. Scouts and workers run in a process of their own, so a shell call stopped by its time limit stops only the waiting, and running the same command again picks up the result. The scout may assign only skills a worker in that copy actually has, which token-eater reads from a session that sends no model request. Besides the five starting skills, each run offers its scouts other installed skills as trials, one per scout, picked by your session, and records what came of it, so the skills a cheap worker is trusted with can grow. Every scout proposes up to three small jobs, each with a command that shows the problem. Your session runs those commands itself and keeps only the jobs whose claim holds and that you would keep even if the tokens were free.
2. **It freezes the check before any work starts.** Your session writes each job's check as scripts, and `eat.py check` runs them on the unchanged code: the repo's own tests, type checks and lint must pass there. For a refactor, a script prints the behaviour to keep, and a deliberate one-line break must change what it prints. For a bug fix, a script must fail because of the bug. Once frozen, the check cannot change.
3. **A cheap worker session does the job** in its own throwaway copy of the repo, at the commit the check ran on.
4. **The frozen check judges the result.** `eat.py judge` re-runs it on the worker's copy and fails any change outside the job's files and their tests. Your session then reads the change itself. The worker's own report never counts as evidence.
5. **What passes lands as a pull request.** `eat.py land` applies the change to your main branch as it is now and runs the check again there, so a change that main has since overtaken is never pushed. The description lists every check and its result. If your instructions or the repo's say a session merges its own pull requests, it merges once CI passes. If they don't, the pull request stays open for you to merge.

`/token-eater preview` stops after step 2 and shows what it would do. By then the scouts have already spent credit. `/token-eater resume <run>` carries a stopped run on from where it was. `/token-eater owner/repo` limits the run to the repos you name.

## What it needs

- [hov-router](https://github.com/StartupBros-com/hov-router) with an xAI (Grok) route. The workers run on that route, and the router's price figures enforce each session's budget.
- The GitHub CLI, signed in (`gh auth login --web`).

**No hov-router?** A bare `/token-eater` says so and runs the earlier flow instead. You pick a service whose own CLI you're signed in to (Grok, Codex or Claude), and it opens a draft pull request. `/token-eater manual` starts that flow directly; its guide is `skills/token-eater/MANUAL.md`.

## What it costs

On 2026-12-07 and 08, at the router's list price, a worker cost $0.49 to $0.94 on a job naming one fix and $3.02 on a six-file refactor. A scout cost $1.21 to $4.44 on small and mid-size repos, and $19.02 on one large repo before the router stop existed. Scouting is most of the bill, so each scout has a budget, 25 minutes and $8 by default, and stops when the router's figure reaches it. Claude Code's own estimate for this model has run anywhere from about right to 2.8 times too low, so token-eater reads the router instead.

## Safety

- **Your source code goes to the worker's provider.** Scouts and workers send the repo's code to xAI through the router and run its code on your machine. Starting `/token-eater` on your own repos is your go for that. Someone else's repo needs its owner's go first.
- **Workers can't push by accident.** Each scout and worker gets its own fresh copy of the repo with no push target. Its GitHub tokens, git's credential helpers and git over SSH are switched off, so a `git push` fails. A session that set out to undo that could, so this is a guard against mistakes, not a sandbox. Only your session pushes, and only work that passed its check.
- **Off-limits work.** It never proposes security, auth, credentials, billing or anything else that moves money, migrations, CI config, outside messaging, or copy your members or customers read.
- **A throwaway copy is not a sandbox.** Code the worker runs can reach your files and network, the same as anything you run yourself.

## Status

🧪 Beta. A person starts it by typing `/token-eater`; it never starts itself.

## For builders

`skills/token-eater/SKILL.md` is the run. `scripts/eat.py` is its tooling: `meter`, `repos`, `skills`, `scout`, `check`, `work`, `judge`, `land`, `record`, `status` and `spend`, each printing JSON. `prompts/` holds the scout and worker prompts and `skills.md`, the menu of skills a scout can assign: the five measured to suit a cheap worker, cut to the ones a worker has. `eat.py skills` lists every skill a worker would have, with its description and past verdicts. Pass `--skills <file>` to offer others.

## Releases and HoVStack

This plugin lives at `plugins/token-eater/` in [StartupBros-com/hov-stack](https://github.com/StartupBros-com/hov-stack/tree/main/plugins/token-eater). A `VERSION` bump merged to hov-stack main tags `token-eater--v<version>`, and hov-stack's release workflow drafts the release once the plugin's CI passes. The marketplace entry is then repinned, the release is published, and the release train announces it. See the [plugin release recipe](https://github.com/StartupBros-com/hov-stack/blob/main/docs/release/plugin-release-recipe.md).
