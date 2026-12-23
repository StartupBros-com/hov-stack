## Highlights

- With hov-guard's stand-ins on, a script that discards uncommitted Git changes has them copied first, and prints how to get them back.

## Upgrade

Where hov-guard's `rm` stand-in is installed, `./setup --update` now installs a `git` stand-in beside it, and it is on wherever that folder is first on `PATH`. It copies into the `work-copies` store, so it does nothing on a machine where that store was never made. `HOV_GUARD_GIT=off` in the environment turns it off.

## Details

- `git reset --hard`, `git checkout <path>`, `git restore`, `git clean`, a forced switch, an aborted merge or rebase and `git worktree remove` copy the checkout before they run. It works however deep in scripts the call is, because it sits on `PATH` and reads no command text. It never refuses, and git's output and exit code are unchanged.
- `work-copies.py save --worktree PATH [--ignored]` copies one checkout on request, also while a full pass is running.
