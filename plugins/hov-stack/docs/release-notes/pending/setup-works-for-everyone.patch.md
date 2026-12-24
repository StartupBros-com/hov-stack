## Highlights

- Typing /hov-setup again now offers to check what you already have, and finishes a tool that was left half set up instead of installing it again.
- The setup menu shows every coding tool. With nine on offer, the last one could be left out.
- The Windows browser bridge counts as ready only once it has read a page and taken a picture of it.

## Upgrade

- The `cass-rerank-local` skill is gone, because the command it ran no longer exists. Use the `hov-search` skill to search past sessions; `/hov-setup` offers the program it needs.

## Details

- With a custom Claude config folder (`CLAUDE_CONFIG_DIR`), setup puts the synthetic-panel skill there, not in `~/.claude`.
- synthetic-panel's skill comes from the corrected commit, whose text gives the right download size.
