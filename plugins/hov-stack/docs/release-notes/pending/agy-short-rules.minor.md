## Highlights

- Antigravity now loads the same short working rules as Claude Code, about half the old length, so more of its attention stays on the task you gave it.

## Upgrade

Run `./setup --update`, or `bash agy/sync.sh install`, to replace the rules file Antigravity reads. Your private `<overlay>/agy/AGENTS.private.md` is still appended after it.

## Details

- `agy/AGENTS.md` holds the shared working rules and what only applies to Antigravity: the list of steps that need your go, no unattended runs, how to use skills written for Claude Code, and mail from other agents.
- General coding advice, page layout rules and the list of data tools are gone. The `data-source-clis` skill holds the tool rules.
