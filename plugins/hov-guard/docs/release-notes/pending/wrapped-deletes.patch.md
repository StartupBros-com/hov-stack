## Highlights

- When a git reset behind sudo or env throws away uncommitted work, the agent now gets the command that brings it back.
- A find that would delete a whole Git checkout is refused, and a checkout emptied together with its .git folder can be restored from the copies.

## Details

We ran the test commands of another guard, cc-safety-net, against hov-guard and found sixteen it lost and should not have:

- `git reset --hard` behind `sudo` or `env`. The files were already copied, but nobody was told.
- `find . -exec rm -rf {} \;`, which empties a checkout with its `.git`. It is refused now, unless the find leaves `.git` alone.

On the 198 commands of that list that do harm, not counting those that download a script and run it, nothing is lost now on 191 with hov-guard, up from 175, and on 193 with DCG and its packs. Of 1,409 ordinary commands hov-guard still stops 14, and DCG with its packs 326.

`curl … | sh` is still let through on purpose, and the README now says so.
