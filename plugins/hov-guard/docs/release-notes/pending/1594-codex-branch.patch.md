## Highlights

- In Codex, hov-guard now has an install line of its own, so an update no longer stops all your commands until you approve it again.

## Upgrade

If you use hov-guard in Codex, run these once, then start `codex` and choose "Trust all and continue":

```bash
codex plugin marketplace add StartupBros-com/hov-stack@codex
codex plugin add hov-guard@hov-codex
codex plugin remove hov-guard@hov
```

Codex updates plugins by itself when it starts, and after any change in one it refuses every command until you have approved the plugin again. What you install with these lines changes only for a fix that matters in Codex.

If you added rules for hov-guard to `~/.codex/rules/default.rules`, change `hov-guard-hov` in their path to `hov-guard-hov-codex`.

Nothing changes in Claude Code, omp and Antigravity CLI.
