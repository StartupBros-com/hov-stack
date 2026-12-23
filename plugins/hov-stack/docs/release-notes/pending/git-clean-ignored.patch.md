## Highlights

- git-guard now refuses every spelling of a `git clean` that deletes ignored files, and the agent's own override does not clear it.

## Upgrade

Nothing to do. `./setup --update` rebuilds the hooks.

## Details

- `git clean -fdX` and `git clean --force` were not refused at all. They are now, like `git clean -fd`.
- With `-x` or `-X`, `ALLOW_DESTRUCTIVE_GIT=1` no longer clears it. It takes local databases and `.env` files that no commit holds, and the copy the `git` stand-in makes first leaves out ignored folders and files over 5 MB. `git clean -ndx` still lists what would go.
