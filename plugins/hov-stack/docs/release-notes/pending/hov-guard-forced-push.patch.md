## Highlights

- With hov-guard on, a script's forced push no longer overwrites commits you have never fetched, and a remote branch it deletes can be put back.
- A clean or a removed worktree no longer takes another repository, worktree or changed submodule inside it along.

## Upgrade

Nothing to do where hov-guard's stand-ins are on: the next update builds the new `git` one. They are still off by default.

## Details

- `git push --force`, `-f` and `+<branch>` are refused when the branch or tag on the remote is at a commit this clone does not hold. After a `git fetch` the same push goes ahead, and the command that puts the old commits back is printed. `--force-with-lease` is unchanged.
- The same holds for a push that a `remote.<name>.push` setting forces, for every address the remote pushes to, and in a partial clone.
- `git clean -ffd`, `git worktree remove` and a reset or checkout that goes into submodules are refused when they would take a repository or worktree inside, or changed files in a submodule. `git clean -ffd <that folder>` and `HOV_GUARD_GIT=off` go ahead.
- `git push --delete` fetches the branch first when this clone lacks its commits, then prints how to bring it back.
- `git stash clear` prints the commits of the stashes it drops.
- On a machine without `work-copies.py`, the `git` stand-in keeps the changes that a reset, checkout or clean throws away in a commit that no branch leads to. Git deletes it after two weeks.
