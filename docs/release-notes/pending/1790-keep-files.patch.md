## Highlights

- hov-guard can keep files Git does not hold, such as an untracked .env, before each command, and tell the agent how to restore one that a command destroyed.
- When one agent's command undoes what another agent has written in a file and not committed, hov-guard keeps that version and asks the agent to put both changes together. Subagents of one session count as agents of their own.
- hov-guard follows a command's own variables, so removing a build folder named in one is no longer refused.

## Details

Both are part of the installable hov-guard, which has [a repository of its own](https://github.com/StartupBros-com/hov-guard) now and which `./setup` installs switched off. The file copies are a separate hook that `./setup` does not register: `tools/hov-guard/README.md`, "The file copies". In Codex and Antigravity the hook that checks a command makes the copies too, and those agents are not told of a loss.

A reset or a drop on another machine is refused also when only a setting of the client says so, such as `PGHOST`, a service name or a database URL, and whatever the database is called.
