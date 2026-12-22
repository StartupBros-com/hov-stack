## Highlights

- Uncommitted files and unpushed commits can now be copied every ten minutes, so work lost to a wiped folder, a removed worktree or a reset comes back with one command.

## Details

- `scripts/work-copies.py` (`save`, `list`, `restore`, `prune`): covers every worktree of every repository `scripts/lib/wt-roots.sh` finds, reads them without writing anything, and keeps a private store (`WORK_COPIES_DIR`, `WORK_COPIES_KEEP_DAYS`). It does not hold ignored files, databases, files outside repositories or files over 5 MB.
- `systemd/work-copies.{service,timer}` is installed by `./setup --enable-units` and not enabled by it: `systemctl --user enable --now work-copies.timer`.
