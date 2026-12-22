## Highlights

- Setup no longer offers Pro Gate. The plugin has left the marketplace, and new sessions stop loading it after the marketplace refreshes.

## Upgrade

If you installed `pro-gate`, its services keep running until you stop them. [How to remove what it installed](https://github.com/StartupBros-com/pro-gate#removing-it).

Two leftovers that page does not cover:

- If you ran this repository's Windows skill sync for Codex, delete the `pro-gate` link in `%USERPROFILE%\.agents\skills`.
- If you ever copied the skill in by hand, delete `~/.claude/skills/pro-gate` and `~/.claude/agents/oracle-reviewer.md`.

## Details

- `/hov-setup` no longer lists `pro-gate`, checks for it or walks through its Google sign-in.
- The marketplace records `pro-gate` as retired, so Claude Code treats an installed copy as gone rather than as a plugin that failed to load.
