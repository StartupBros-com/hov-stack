# hov-guard for Codex

This branch is a small plugin marketplace for Codex with one plugin in it: [hov-guard](https://github.com/StartupBros-com/hov-stack/blob/main/plugins/hov-guard/README.md), which refuses the commands nothing can bring back.

```bash
codex plugin marketplace add StartupBros-com/hov-stack@codex
codex plugin add hov-guard@hov-codex
```

Then start `codex`. Where it says "Hooks need review", choose "Trust all and continue". Until you do, Codex skips hov-guard and nothing is checked.

Codex updates plugins by itself when it starts. After any change in one it refuses every command until you have approved the plugin again. So this branch changes only for a fix that matters in Codex. Everything else is on [main](https://github.com/StartupBros-com/hov-stack).
