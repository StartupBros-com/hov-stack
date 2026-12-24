## Highlights

- Cleaning up a run by hand now keeps a worktree with another one inside it, however you type its path. Before, uncommitted files in both could be deleted.
- A .env in a folder that git ignores as a whole now keeps its worktree, like any other .env file.

## Details

A `.env` in an ignored folder that is, or is under, `node_modules`, `.venv` or `venv` still does not count: installing the dependencies brings it back.
