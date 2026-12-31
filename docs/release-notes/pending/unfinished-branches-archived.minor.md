## Highlights

- Worktree cleanup now deletes a local branch once its pull request has merged.
- Unfinished work that exists only on your disk moves into one archive, and its branch goes once your backup has it.
- Start a task with a similar name and you get the command that brings the old work back.

## Details

`wt-sweep.sh` now ends with `scripts/branch-archive.py`. It skips the default branch, `campaign/*`, a branch checked out in a worktree or named by a Claude Code job, and one that moved in the last 24 hours. Work that exists only on this disk is archived after a week without a change. The archive is a git bundle in `~/.claude/git-archive/branches`, checked to hold every object the default branch lacks, plus a line in `INDEX.tsv`. Nothing is pushed. In a shallow clone, the missing history is fetched first when a branch builds on it.

An archived branch is deleted only when `HOV_BACKUP_READ`, set in the overlay's `env`, names a program that returns the bundle unchanged from your newest backup. Without it the branch stays. The sweep exits 1, so the unit's failure alert fires, when no repo gets an answer from GitHub or the backup still lacks an archive after 3 days. An old worktree far behind main used to be bundled and its branch deleted at once; it now takes the same path as the rest. `scripts/branch-triage.sh` is gone, because this replaces it.
