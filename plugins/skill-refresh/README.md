# skill-refresh

Edit a skill, and the Claude Code chats that are already using it keep following the old version. Claude Code reads a skill when a chat loads it and does not tell the chat when the file changes. After a long chat is compacted, loading the skill again can even [hand back the old text](https://github.com/anthropics/claude-code/issues/116135).

This plugin tells the chat what changed, at its next step:

```text
The file of the /bindery skill has changed since this chat loaded it, so the copy in this context is old.
These are all the changes, so there is no need to read the file again ("-" is gone, "+" is current). ...

In "## Sewing":
- Use thread 25.
+ Use thread 30.
```

## Install

In Claude Code:

```text
/plugin marketplace add StartupBros-com/hov-stack
/plugin install skill-refresh@hov
```

The chat you install it from has it at once. In any other open chat, run `/reload-plugins`, or start a new one. It needs Node.js 18 or later. On Windows it needs Git Bash.

If you installed the whole harness with `./setup` and let it write your `settings.json`, you already have this. The plugin notices and stays quiet.

## What it does

- **While a chat is using a skill:** after each step and at each prompt it checks whether the file of a loaded skill is newer. If it is, the chat gets the changed lines, once for each edit.
- **For a skill with named arguments:** the first check records a fingerprint of the file. A later edit prompts the chat to read the file again. The chat already has the argument values filled in, so the reminder leaves out the changed lines.
- **After a compaction:** it does the same for every skill the chat had loaded, and again if the chat is handed the old text on a reload.
- **When a lot changed:** it gives the path of the file and asks the chat to read it, instead of pasting everything.
- **When a skill's plugin is updated:** it points the chat at the installed version.

When nothing has changed it adds nothing to the chat. The check compares file times in the shell, about 5 ms a step.

## Does it work?

We edited a skill while a chat was using it, then gave the chat a task the edited line decides. 40 made-up skills, Claude Sonnet 5.6, clean Claude Code. Chats that followed the current version:

| | followed the edit | text added |
| --- | --- | --- |
| Claude Code as it comes | 0 of 144 | |
| Our first fix, which spoke only after a compaction | 63 of 144 | about 600 tokens |
| This hook | 143 of 144 | none on balance |
| A hook modelled on opencode's: the changed lines, and the whole file again after a compaction | 143 of 144 | about 2,900 tokens |

What to know about those numbers:

- The skills were made up so that a chat could not know the answer another way. Every edit changed one rule that the next command depended on.
- [The benchmark, its rules and every chat behind the table](https://github.com/StartupBros-com/hov-stack/tree/main/tools/skill-freshness) are in this repository, with the other ways we tried.
- The table was measured with the hook as it runs in our own harness. We then ran 20 more chats with it installed as this plugin, beside settings that were already there, and all 20 followed the edit. Those are not in the results files.

## What it does not do

- It cannot reach a command the chat is already writing when you save. The step after that hears of it.
- It speaks to the main chat. A subagent that loaded a skill of its own is not told.
- It watches `SKILL.md`, not the other files in a skill's folder.
- It shows lines only from a `SKILL.md` among your own skills and plugins, or one that really lies in the project you have open or in a folder above it, where Claude Code looks for skills too. For any other, such as a link in a cloned project that leads to a private file, the chat gets the path only, and your permission rules decide whether Claude may read it. The same goes for a skill you load from another folder with `--add-dir` or `--plugin-dir`.
- We have run it on Linux. It is plain `sh` and Node, but nobody has tried it on macOS or Windows yet.

## Remove it

```text
/plugin uninstall skill-refresh@hov
```

It sends nothing anywhere. It keeps a list of the skill files each chat uses in `~/.claude/run/skill-watch/`, and clears a chat's list once it has gone 14 days without a skill being loaded or changed.
