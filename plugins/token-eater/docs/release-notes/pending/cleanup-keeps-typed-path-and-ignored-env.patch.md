## Highlights

- Cleaning up a run by hand keeps a worktree that has another worktree inside it, however you type the path: with a trailing slash, relative, or through a symlink. Before, both were removed, uncommitted files included.
- A `.env` inside a folder that git ignores as a whole, such as `private/.env`, now keeps its worktree like any other `.env`.

## Details

A `.env` in an ignored folder that is, or is under, `node_modules`, `.venv` or `venv` still does not count: installing the dependencies brings it back.
