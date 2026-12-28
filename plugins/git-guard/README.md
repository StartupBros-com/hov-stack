# git-guard

Stops an agent before a git command that is hard to take back, and tells it what to run instead.

```text
$ git commit -m "fix the login page"      (typed by an agent, on main)

Blocked: git commit on main. Doctrine: never commit or push directly to main/master —
work in a worktree/branch and ship via PR. If this is genuinely intended, prefix the
command with ALLOW_MAIN_COMMIT=1.
```

The agent then makes a branch and commits there. Current versions of Claude Code usually make a branch before they get this far; the guard is for the times they do not. The refusal comes from a hook, not from a model, so it works in every permission mode, `bypassPermissions` included.

The guard stops what you did not ask for. If you tell the agent to push to main, it can put the override in front of the command itself. In the default permission mode Claude Code still asks you first; with `bypassPermissions` it does not.

## Install

In Claude Code:

```text
/plugin marketplace add StartupBros-com/hov-stack
/plugin install git-guard@hov
```

Open a new session. It needs git, Node.js 18 or later, and Claude Code 2.1.295 or later. On Windows it needs Git Bash.

If you installed the whole harness with `./setup`, you already have this guard. Leave the plugin out.

## What it refuses

| Command | Why | To let one through |
| --- | --- | --- |
| `git commit` or `git push` on `main` or `master`, and a push that lands there from another branch | work reaches main through a pull request | `ALLOW_MAIN_COMMIT=1` |
| `git push --force`, `reset --hard`, `clean -f`, `checkout -- <file>`, `restore`, `branch -D`, `stash drop`, deleting a remote branch, and others like them | they lose changes or history | `ALLOW_DESTRUCTIVE_GIT=1` |
| `git push --mirror`, `git clean -x` | they delete other people's branches, or ignored files such as `.env` that git cannot bring back | nothing: run it yourself |
| `git add -A`, `git add .` | they sweep in secrets and stray files | name the files, or `git add -u` |
| setting `core.hooksPath`, `core.fsmonitor` or a `!` alias | they make git run a program later | `ALLOW_GIT_CONFIG_EXEC=1` |

Each refusal names the safer command, so the agent usually carries on by itself.

## Why not a deny rule?

Claude Code's own `permissions.deny` rules match the text of a command. `Bash(git push *:main)` stops `git push origin HEAD:main`, but not a plain `git push` or `git commit` typed while you are on `main`. The guard asks git which branch you are on. Deny rules cannot be overridden from the command, so add them too if you want a hard stop.

## Change what it does

Put the variable in front of one command, or set it for a project in `.claude/settings.json`:

```json
{ "env": { "ALLOW_MAIN_COMMIT": "1" } }
```

That one suits a project you keep on `main` with no pull requests. An override only takes the guard out of the way: your own permission rules still decide whether the command runs.

To also refuse `Co-Authored-By: Claude` lines in commits and pull requests, set `ALLOW_AI_TRAILER` to `0` in the same file. It is off unless you set it, because Claude Code adds that line by default.

## What it does not do

- It reads the command an agent is about to run. A script that calls git from inside a file, or a command built to hide what it does, gets past it. It prevents accidents; it is not a sandbox. Keep branch protection on for a repository that matters.
- It is not a replacement for GitHub's branch protection, which is the stronger lock where you have it. The guard covers what that cannot: a commit on your local `main`, which GitHub never sees, and private repositories on a free personal plan, where GitHub does not offer branch rules.
- It checks the Bash and Monitor tools, not the PowerShell tool.
- It lets `git worktree remove` through. Git deletes that whole folder, and with it any ignored file such as `.env`, without a warning. [hov-guard](../hov-guard) keeps a copy first and tells the agent how to get it back, and the two work together. Without it, copy out what you need first.
- It covers git. It does not stop `rm -rf` or a dropped database. [hov-guard](../hov-guard) refuses the worst of those.

If the guard cannot start, for example because Node.js is missing, commands that mention git are blocked until it is fixed. A command that does not mention git costs about 3 ms; one that does costs about 60 ms.

## Remove it

If you added git-guard on claude.ai, remove it there. To turn it off just in Claude Code, open `/plugin`, choose **Installed**, and disable git-guard.

If you installed it from the House of Vibe marketplace, run:

```text
/plugin uninstall git-guard@hov
```

It keeps no files, sends nothing anywhere, and logs nothing.
