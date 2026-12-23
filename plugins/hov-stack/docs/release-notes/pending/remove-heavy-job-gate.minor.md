## Highlights

- Full harness installs: builds and type checks no longer wait for each other. The hook that let one build run at a time, and refused the rest with exit 75, is gone.

## Upgrade

Full harness installs can run `./setup --update`. If your overlay `settings.json` registers `heavy-job-admission.js`, you can delete that entry.

## Details

- On Linux with systemd, each Bash command keeps its own memory and swap cap from `claude-env.sh` (`CLAUDE_CODE_TOOL_MEMORY_LIMIT`, 4 GiB of each by default). Commands in one of Claude Code's own `claude-code-bash` pools share that pool's cap.
- Turborepo is no longer forced to one task at a time. It runs up to 10 unless your repo or `TURBO_CONCURRENCY` sets fewer.
- Commands with `--parallel`, a `TURBO_CONCURRENCY` override, a trailing `&` or `eval` around a build are no longer refused.
- The script path stays as a no-op, and so does the `heavy-job-admission` subcommand of `hov-hooks`.
