## Highlights

- The git stand-in refuses the few git commands whose loss nothing can bring back, also from a script, a makefile or xargs.
- It asks git what would go first, so the same command in a tidy repository still runs.

## Upgrade

Nothing to do. Where the stand-in is installed, `./setup --update` rebuilds it. `HOV_GUARD_GIT=off` still turns it off.

## Details

- `git prune`, `git gc --prune=now` and `git reflog expire --expire=now` are refused when a dropped stash, an amended commit or a deleted branch would go with them. An age such as `2.weeks.ago` runs.
- `git push --mirror`, and a push with `--prune`, are refused when the remote has a branch or tag this clone does not have, or, for a mirror, one that moved on without it.
- `git clean -x` and `-X` are refused when they would take an ignored folder no build makes again, or an ignored file no copy holds. `git clean -xdf node_modules .cache`, which names what it means, runs.
- When git cannot say what would go, those commands are refused. Every other git command is passed on as before.
- After it copies changed files, the stand-in checks once more for ignored files another agent wrote meanwhile.
- Still not seen: `/usr/bin/git` by its full path, an emptied `PATH`, and what git starts itself, such as a hook or an alias that begins with `!`.
