## Highlights

- git-guard refuses a git clean that deletes ignored files, and the agent's own override does not clear it.
- git-guard sees a git command that stands behind a bracket, a shell keyword, a wrapper such as env or timeout, or a full path.

## Upgrade

Nothing to do. `./setup --update` rebuilds the hooks.

## Details

- `git clean -fdX` and `git clean --force` were not refused at all. They are now, like `git clean -fd`.
- With `-x` or `-X`, `ALLOW_DESTRUCTIVE_GIT=1` no longer clears it. It takes local databases and `.env` files that no commit holds, and the copy the `git` stand-in makes first leaves out ignored folders and files over 5 MB. `git clean -ndx` still lists what would go.
- `(git reset --hard)`, `then git reset --hard`, `env A=1 git reset --hard`, `git fetch & git reset --hard`, `git reset "--hard"` and a command carried on with a backslash used to pass. Every git-guard rule now applies to them, and the overrides are read in the same places.
- Quotes, comments and heredocs are read in one pass, as the shell reads them. An apostrophe in a comment no longer hides the command after it, and a command named in a comment is no longer refused.
- A `cd` inside brackets or an `if` counts to the end of that block, so a commit is judged in the folder it runs in.
- Still not seen: git inside `$( )`, in a quoted script such as `sh -c "..."`, or started by `xargs` or `find -exec`.
