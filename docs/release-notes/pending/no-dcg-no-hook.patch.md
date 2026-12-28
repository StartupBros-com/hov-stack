## Highlights

- After you uninstall DCG, setup now takes its hooks out of Claude Code and Antigravity CLI. A leftover hook in Claude Code checked nothing.

## Details

`./setup --sync` and `sync.sh apply-settings` drop DCG's entry from `~/.claude/settings.json` when there is no `~/.local/bin/dcg`. `agy/sync.sh install` drops its group from agy's hooks file when the program that the hook names is gone. A link that leads nowhere counts as a broken install, so Claude Code keeps the hook then.

Codex numbers its hooks by place and remembers your approvals by that number. If DCG stands first in `~/.codex/hooks.json`, empty its `hooks` list instead of deleting the entry: the hooks after it then keep their numbers and approvals.
