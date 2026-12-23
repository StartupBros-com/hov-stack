## Highlights

- hov-guard now also stops wiping a Windows disk or profile, pushing to a hosted Supabase database, and sending a credentials file to GitHub.

## Upgrade

Nothing to do. The new checks run where `HOV_GUARD_COMMANDS=on` already is, and `./setup --update` rebuilds the checker and the hooks.

## Details

- More ways to lose a disk or a volume: `ddrescue`, `badblocks -w`, `nvme`, `sg_format`, `hdparm`, `mdadm`, `nwipe`, `scrub`, `wipe`, `diskutil`, `btrfs subvolume delete`, and `lvreduce` without `-r`.
- What `powershell.exe` and `cmd.exe` are handed is read for erasing a disk and for deleting a drive, a user's folder or a virtual machine's disk file.
- A folder further down a Windows drive, and `~/backups` or a folder directly in it, needs naming in `HOV_GUARD_REMOVE`, from `rm` or from PowerShell. A backup of the home folder does not reach them.
- Over `ssh`, so does a folder on mounted storage or at the top of a home or data folder.
- Hosted Supabase: `db push`, `migration down`, `storage rm`, `config push`, `branches delete`, `secrets unset`, a removal by `db query`, and a migration file, or a loop over them, typed into `psql`. The local database is left alone.
- SQL: `DROP COLUMN`, and an `UPDATE` with no `WHERE`. A variable for the database's address no longer stops the reading.
- GitHub: deleting an issue, a gist, a release or a file of one, changing who can see a repository, and handing over a file such as `.env` as text, an attachment or piped input.
- A script that `echo`, `printf` or `cat <<EOF` pipes into a shell, Python, Node or `ssh` is read like a here-document.
- `git-guard` and `hov-guard` now also read the commands of the Monitor tool.
- `git-guard` treats `git branch -d -f` as the `-D` it is.
