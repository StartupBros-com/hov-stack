## Highlights

- git-guard now refuses a mirror push, and its override no longer lets an agent erase git history for good.

## Upgrade

Nothing to do. `./setup --update` rebuilds the hooks.

## Details

- `git push --mirror` and `git push --prune` are refused: they delete every branch on the remote that this clone does not have. `ALLOW_DESTRUCTIVE_GIT=1` clears `--prune`; `--mirror` also writes main, so it needs `ALLOW_MAIN_COMMIT=1` as well.
- `ALLOW_DESTRUCTIVE_GIT=1` no longer clears `git reflog expire --expire=now`, `git gc --prune=now` or `git prune`. Nothing brings back what they erase.
- A refusal no longer says that DCG stands behind the guard. It says when the override fits and when to ask the operator.
