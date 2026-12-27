## Highlights

- Editing a JavaScript or TypeScript file in a project you have not trusted no longer runs that project's own formatter.

## Details

The auto-format hook runs the Biome or Prettier that a project ships, with the project's own config. It now does so only under `~/SITES` or in a folder Claude Code's record says you trust, a trusted repository's worktrees included. A submodule counts as a repository of its own, as it does in Claude Code. If formatting stops in one of your own projects, start `claude` there once and accept the trust prompt.
