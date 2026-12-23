## Highlights

- git-guard now refuses a mirror push, and its override no longer lets an agent erase git history for good.

## Upgrade

Nothing to do. `./setup --update` rebuilds the hooks.

## Details

- `git push --mirror`, and `git push --prune` over more than a named branch, are refused: they delete branches on the remote that this clone does not have. `ALLOW_DESTRUCTIVE_GIT=1` clears `--prune` only.
- `ALLOW_DESTRUCTIVE_GIT=1` no longer clears `git reflog expire --expire=now`, `git gc --prune=now` or `git prune`. They erase what git recovers other losses from.
- `ALLOW_MAIN_COMMIT=1` on one git command no longer ends the check of the commands after it.
- A refusal no longer says that DCG stands behind the guard. It says when the override fits and when to ask the operator.
