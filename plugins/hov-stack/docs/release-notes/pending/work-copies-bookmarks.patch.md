## Details

- `scripts/work-copies.py`: a commit counts as pushed only when a ref that a remote's fetch rule fills still reaches it. Bookmarks other tools keep under `refs/remotes/` (such as `pr-merged/` from `wt-done`) no longer hide unpushed commits from the copy.
