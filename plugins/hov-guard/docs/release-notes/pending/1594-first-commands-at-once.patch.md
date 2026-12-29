## Highlights

- On Windows, the first commands of several sessions no longer get in each other's way after an install or an update. Some harmless ones used to be refused.
- If you came from DCG and ran only its uninstall command, DCG may have put itself back. The README now says how to take it out for good.

## Details

The first session after an install or an update downloads hov-guard's program. When several sessions or commands did that at the same moment on Windows, some could not put the program in place, because Windows lets nobody write over a program that is running. A command that looks like a delete was then refused, with the message that the program could not be downloaded.

We started 36 harmless `rm -rf build` commands at once on Windows, three times. The version before refused 52 of the 108. This one refuses none.

The README's steps for coming from DCG were wrong. By default DCG puts its hook back into Claude Code the next time any agent calls it, also in the session where you just ran `dcg uninstall`. If you followed them, look for `dcg` in Claude Code's `settings.json`. The README now uses DCG's own uninstaller. If you keep DCG for another agent, one line switches it off in Claude Code only.

The README also names both things hov-guard uses the network for. It downloads its own program, once for each version. And before a `git push` that would delete or write over a branch or a tag, it asks that Git remote what is there, and fetches what would be deleted so that it can be put back. It did both before; the README named only the first.

The program also has a new mode, `--refuse`, which refuses a command or says nothing. This plugin does not use it. It is for [the edition](https://github.com/StartupBros-com/hov-stack/tree/main/tools/hov-guard/directory) we are preparing for Anthropic's plugin directory. What hov-guard refuses has not changed.
