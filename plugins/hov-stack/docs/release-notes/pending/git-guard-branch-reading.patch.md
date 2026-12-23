## Highlights

- git-guard lets you make a branch and commit to it on one line, and catches pushes to main that name it in quotes or through a variable.

## Upgrade

Nothing to do. `./setup --update` rebuilds the hooks.

## Details

- Passes now: `git switch -c fix && git commit -m x && git push -u origin fix`, and `git push origin other`, both typed on main. They were refused as work on main. `git push --tags` and `git push --dry-run` pass there too, because they change no branch.
- Refused now: `git push "origin" "HEAD:main"`, `b=main; git push origin HEAD:$b`, `git push origin HEAD:heads/main`, and `git switch main && git commit` typed on another branch.
- A named push also reads git's own settings first: with `push.default` set to `upstream`, or a `remote.<name>.push` line, git may push somewhere other than the name says, so the guard judges it by the branch you are on.
- The new branch counts only while every step is joined by `&&`. After `;` or a new line a failed `git switch` would leave the commit on main, so that is still refused.
