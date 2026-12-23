## Highlights

- Trying out an unmerged overlay in one session no longer changes the settings every other session is using.

## Details

At session start, a hook merges the harness and overlay settings into `~/.claude/settings.json`, which all running sessions share and pick up within seconds. A session started with `HOV_STACK_OVERLAY` pointing into a git worktree therefore put that unmerged overlay live for everyone. Once, that named a guard config that did not exist yet, and every session's shell commands were refused for 67 seconds. Such a session now leaves the file alone, starts no background sync, and says so in one line. An overlay in a main checkout or a plain folder works as before, and so does `./setup` run by hand.
