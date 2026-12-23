## Highlights

- Trying out an unmerged overlay in one session no longer changes the settings every other session is using.

## Details

At session start, a hook merges the harness and overlay settings into `~/.claude/settings.json`, which all running sessions share and pick up within seconds. A session started with `HOV_STACK_OVERLAY` pointing into a git worktree therefore put that unmerged overlay live for everyone. Once, that named a guard config that did not exist yet, and every session's shell commands were refused for 67 seconds. The session-start hook, `./setup --sync` and `sync.sh apply-settings` now refuse to merge an overlay that `HOV_STACK_OVERLAY` or `XDG_CONFIG_HOME` points into a linked git worktree, and say which worktree it is. An overlay in a main checkout or a plain folder, and the default `~/.config/hov-stack` wherever it leads, work as before.
