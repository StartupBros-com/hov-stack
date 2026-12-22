## Highlights

- Full harness installs: landing a pull request now says when the main branch is already failing its own tests, with a link to the failed run.

## Details

`scripts/pr-land.sh` adds `main is red: <workflow> <run link>` to its one-line verdict when a workflow's last finished push run on the base branch failed, and says so when it could not read those runs. It never holds a merge or changes the exit code. A break caused by the merge itself shows at the next landing, because its run has not finished yet.
