## Highlights

- Full harness installs: Bash commands are no longer rewritten into script files, and grep patterns are no longer refused for cost.
- Full harness installs: Claude Code chats no longer run your repo's verify command each time a turn ends.
- All three hooks still ship in this release, and you can turn any of them back on in your private overlay. A later release deletes them.

## Upgrade

Full harness installs can run `./setup --update`. Where setup has a record of creating `settings.json`, or `sync.sh` keeps its own record of it, the merge drops the turn-end entry, unless you changed it. With neither record, delete the `Stop` entry for `verify-on-stop.js` yourself, or run `./setup --adopt` to see the merge.

To get one back, add its entry to the overlay's `settings.json` (normally `~/.config/hov-stack/settings.json`), keep only the parts you want, and run `./setup --sync`:

```json
{
  "hooks": {
    "PreToolUse": [
      { "matcher": "Bash", "hooks": [
        { "type": "command", "command": "\"$HOME/.claude/hooks/bin/node-hook\" \"$HOME/.claude/hooks/PreToolUse/shape-rewrite.js\"" },
        { "type": "command", "command": "\"$HOME/.claude/hooks/bin/node-hook\" \"$HOME/.claude/hooks/PreToolUse/grep-cost-guard.js\"" }
      ] }
    ],
    "Stop": [
      { "matcher": "*", "hooks": [
        { "type": "command", "command": "\"$HOME/.claude/hooks/bin/node-hook\" \"$HOME/.claude/hooks/Stop/verify-on-stop.js\"", "timeout": 270 }
      ] }
    ]
  }
}
```

## Details

- `shape-rewrite` turned a command that Claude Code's worktree check refuses into a script. That refusal now reaches the agent as written.
- `grep-cost-guard` refused some `grep` regexes and pattern files, and ran a pattern held in a variable under a time and memory limit. Those commands now run unchanged.
- The other Bash guards answer as before. A command that `grep-cost-guard` used to refuse first now gets whatever they say about it.
- `claude-loop.sh` and omp no longer run the turn-end verify either; CI is what checks their work. Antigravity registers its own copy and still does.
