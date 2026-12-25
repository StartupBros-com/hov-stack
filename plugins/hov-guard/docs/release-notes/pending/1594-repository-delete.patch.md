## Highlights

- Your agent can now delete a GitHub repository when you ask for it. It gets one line that saves a copy of the code and its history first, and deletes only if the copy worked.

## Details

- `gh repo delete owner/name` was refused with no way past it. The refusal now prints one line that makes a mirror clone in your home folder and then deletes the repository, with `HOV_GUARD_REMOVE=owner/name` in front. For a command on another machine, in a container, as another user or with another GitHub server it asks your agent to look first instead.
- The copy holds the commits, branches and tags. It does not hold issues, pull requests, releases, the wiki or LFS files. GitHub can restore a deleted repository for 90 days, unless a fork of it, or the one it was forked from, still exists.
- A private repository with forks is left alone, because GitHub deletes the forks with it. `gh` checks that since 2.104. The delete is let through only with `--accept-cascading-deletion-of-private-forks=false`, at which an older `gh` stops without deleting.
- `gh api -X DELETE repos/owner/name` and the same call through `curl` stay refused with no override, because they take the forks without asking.
- `gh` started with `docker exec` or `kubectl exec` is now read as well. Deleting a repository, release, issue, gist or secret there is refused, and so are changing who can see a repository and uploading a file of credentials by its name.
