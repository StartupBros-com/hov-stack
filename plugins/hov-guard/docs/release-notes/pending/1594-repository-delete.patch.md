## Highlights

- Your agent can now delete a GitHub repository when you ask for it. It gets one line that saves a copy of the code and its history first, and deletes only if the copy worked.

## Details

- `gh repo delete owner/name` was refused with no way past it. The refusal now prints one line that makes a mirror clone in your home folder and then deletes the repository, with `HOV_GUARD_REMOVE=owner/name` in front.
- The copy holds the commits, branches and tags. It does not hold issues, pull requests, releases, the wiki or LFS files. GitHub can restore a deleted repository for 90 days, unless a fork of it, or the one it was forked from, still exists.
- A private repository with forks is left alone, because GitHub deletes the forks with it. `gh` checks that since 2.104, and an older `gh` stops at the printed line without deleting.
- `gh api -X DELETE repos/owner/name` and the same call through `curl` stay refused with no override, because they take the forks without asking.
