## Highlights

- hov-guard now refuses the ways to lose a home folder, a disk or a storage pool that never touch `rm` on this machine: over `ssh`, by moving the folder away, from inside Python or Node code, or with a volume manager. Everyday cleanup, on this machine and over `ssh`, still runs.

## Upgrade

Run `./setup --update`. The command check stays off unless you switched it on with `HOV_GUARD_COMMANDS=on`.

## Details

- `ssh host '...'` is read as a script with the same rules. Nothing here can see the other machine's disk, so only its `/`, system folders, home folders, disks, volumes and databases count; a folder below them, `/tmp` and a path in a variable all run.
- `mv` of the home folder or a system folder is refused, and so is `chmod -R`, `chown -R` or `chgrp -R` on one. Over `ssh`, giving a home folder to its user still runs.
- `lvremove`, `vgremove`, `pvremove`, `zpool destroy`, `zfs destroy`, `qm destroy` and `pct destroy` run when `HOV_GUARD_REMOVE` names what they delete. ZFS snapshots and dry runs are left alone.
- `shutil.rmtree` and a recursive `fs.rmSync` typed into a command are judged like `rm -r` when the folder is written out.
- `find ... | xargs rm` is judged like `find ... -delete`.
