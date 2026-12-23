## Highlights

- Full harness installs: builds and type checks no longer wait for each other. The hook that let one build run at a time, and refused the rest with exit 75, is gone.

## Upgrade

Full harness installs can run `./setup --update`. If your overlay `settings.json` registers `heavy-job-admission.js`, you can delete that entry.

## Details

- What limits a build's memory now depends on where Claude Code runs. In a WSL terminal, `claude-env.sh` gives each Bash command its own cap (`CLAUDE_CODE_TOOL_MEMORY_LIMIT`, 4 GiB of RAM and 4 GiB of swap by default). Where Claude Code makes its own `claude-code-bash` pool, all commands in the pool share one cap. Anywhere else, such as an ordinary Linux login, a build has no cap; the old hook gave it one.
- Turborepo is no longer forced to one task at a time. It runs up to 10 unless your repo or `TURBO_CONCURRENCY` sets fewer.
- Builds with `--parallel`, a `TURBO_CONCURRENCY` override or a trailing `&` are no longer refused.
- Every `eval` of text built at run time now passes, not only one around a build. The old hook refused them all, so it also stopped `X="git reset --hard"; eval "$X"`. That now runs, as `bash -c "$X"` already did.
- The script path stays as a no-op, and so does the `heavy-job-admission` subcommand of `hov-hooks`.
