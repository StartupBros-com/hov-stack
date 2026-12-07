# token-eater 🍔

Got AI credit that expires unused? token-eater puts it to work on maintenance your repos actually need.

```
/token-eater
```

## What a run does

1. **Your session picks the work.** It looks at the repos you've pushed to most recently and sends a cheap scout session into a fresh copy of each, told to read and not edit, with pushing disabled. Every scout proposes up to three small jobs, each with a command that shows the problem. Your session runs those commands itself and keeps only the jobs whose claim holds and that you would keep even if the tokens were free.
2. **It writes the acceptance test before any work starts.** For a refactor that means rendering or running the code before and after and comparing the output byte for byte. For a bug fix it means a new test that fails first. It also checks that the test catches a deliberate one-line change.
3. **A cheap worker session does the job** in its own throwaway copy of the repo, with pushing disabled.
4. **Your session judges the result** by running the acceptance test and the repo's own tests, type checks and lint. The worker's own report never counts as evidence.
5. **What passes lands as a pull request**, with every check and its result in the description. After that your repo's usual rules apply. Where they let a session merge its own green pull request, it merges once CI passes. Otherwise you merge it.

`/token-eater preview` stops after step 2 and shows what it would do. `/token-eater owner/repo` limits the run to the repos you name.

## What it needs

- [hov-router](https://github.com/StartupBros-com/hov-router) with an xAI (Grok) route. The workers run on that route, and the router's price figures enforce each session's budget.
- The GitHub CLI, signed in (`gh auth login --web`).

**No hov-router?** A bare `/token-eater` says so and runs the earlier flow instead. You pick a service whose own CLI you're signed in to (Grok, Codex or Claude), and it opens a draft pull request. `/token-eater manual` starts that flow directly; its guide is `skills/token-eater/MANUAL.md`.

## What it costs

On 2026-12-07, at the router's list price, a worker cost $0.67 to $0.75 on a job naming one fix and $3.02 on a six-file refactor. A scout cost $1.95 to $19.02, depending on the repo's size. Scouting is most of the bill, so each scout has a budget, 25 minutes and $8 by default, and stops when the router's figure reaches it. Claude Code's own estimate for this model has run anywhere from about right to 2.8 times too low, so token-eater reads the router instead.

## Safety

- **Your source code goes to the worker's provider.** Scouts and workers send the repo's code to xAI through the router and run its code on your machine. Starting `/token-eater` on your own repos is your go for that. Someone else's repo needs its owner's go first.
- **Workers can't push.** Each scout and worker gets its own fresh copy of the repo with no push target, and its GitHub token is turned off. Only your session pushes, and only work it has accepted.
- **Off-limits work.** It never proposes security, auth, credentials, billing or anything else that moves money, migrations, CI config, outside messaging, or copy your members or customers read.
- **A throwaway copy is not a sandbox.** Code the worker runs can reach your files and network, the same as anything you run yourself.

## Status

🧪 Beta. A person starts it by typing `/token-eater`; it never starts itself.

## For builders

`skills/token-eater/SKILL.md` is the run. `scripts/eat.py` is its tooling: `meter`, `repos`, `scout`, `work`, `land`, `record` and `spend`, each printing JSON. `prompts/` holds the scout and worker prompts and `skills.md`, the menu of skills a scout can assign: the five measured to suit a cheap worker. Pass `--skills <file>` to offer others.

## Releases and HoVStack

This plugin lives at `plugins/token-eater/` in [StartupBros-com/hov-stack](https://github.com/StartupBros-com/hov-stack/tree/main/plugins/token-eater). A `VERSION` bump merged to hov-stack main tags `token-eater--v<version>`, and hov-stack's release workflow drafts the release once the plugin's CI passes. The marketplace entry is then repinned, the release is published, and the release train announces it. See the [plugin release recipe](https://github.com/StartupBros-com/hov-stack/blob/main/docs/release/plugin-release-recipe.md).
