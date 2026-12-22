## Highlights

- The ten-minute work copy now also saves unpushed commits that a cleanup tool had bookmarked under `refs/remotes/`; it used to take them for pushed ones.

## Details

- `scripts/work-copies.py`: a commit counts as pushed only when a ref that a remote's fetch rule fills still reaches it. Bookmarks other tools keep under `refs/remotes/` (such as `pr-merged/` from `wt-done`) no longer count.
