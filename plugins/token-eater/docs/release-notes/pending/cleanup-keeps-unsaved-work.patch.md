## Highlights

- Cleaning up after a run no longer deletes edits or new files that someone left in its worktree.

## Details

- `wt.sh cleanup` and `wt.sh sweep` removed the worktree by force, so uncommitted work in it was gone for good. They now keep a worktree that holds uncommitted changes, a `.env`, commits on no branch or another worktree, list what is there and print the command that removes it on purpose. `cleanup` then exits 1. Other files that git ignores still go with the worktree.
- A run whose own gate leaves files that git does not ignore keeps its worktree for the same reason and says so.
