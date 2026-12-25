## Highlights

- Your agent can now delete a GitHub repository when you ask for it. It gets one line that saves a full copy first and deletes only if the copy worked.

## Details

- `gh repo delete owner/name` was refused with no way past it. The refusal now prints one line that makes a mirror clone in your home folder and then deletes the repository, with `HOV_GUARD_REMOVE=owner/name` in front. The copy holds the commits, branches and tags. GitHub can restore the rest for 90 days, unless a fork of the repository or the one it was forked from still exists.
- `gh api -X DELETE repos/owner/name` and the same call through `curl` stay refused and point to `gh repo delete`, which stops at a private repository with forks. The API does not.
- `--accept-cascading-deletion-of-private-forks` stays refused: it also deletes forks that belong to other people, and the copy does not hold those.
