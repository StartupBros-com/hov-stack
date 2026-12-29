## Highlights

- Writing over a disk is refused when the command looks up its name in one of the usual ways. Write the name out and the guard checks whether that disk is in use.
- A sync that deletes is refused when it would put a build in place of your backups or uploads in the cloud or on another machine.

## Details

hov-guard already refused `mkfs`, `wipefs -a` and `dd` on a disk that is in use, but only when the disk's name stood in the command. This one got through, and it wipes the disk your system runs from:

```
sudo dd if=/dev/zero of="$(findmnt -no SOURCE /)" bs=1M count=200
```

It is refused now, and so are the other usual ways: a name from `findmnt`, `lsblk`, `df` or `blkid`, given directly or through a variable, a loop, `read` or `xargs`, and a pattern such as `/dev/sd*`. Rarer ones still get through, such as a name set with `printf -v`. Loop devices, image files and temporary files are left alone, and so are commands that only read a disk.

`aws s3 sync dist/ s3://shop-backups --delete` empties the backups and puts a build there. It is refused when the source is named like build output and the destination is called backups or uploads. The same goes for `rclone sync`, and for `rsync --delete` to another machine. If you mean it, name the destination: `HOV_GUARD_REMOVE=s3://shop-backups`.

We found both by going through the 95 losses hov-guard still missed on the test lists that DCG didn't write. This version stops four of them. Before it went in, we asked the old and the new version about 86,063 commands that agents had really run, as text, without running them, and about 3,524 ordinary commands from the test sets. Every answer was the same.

On DCG's own list nothing changes: 487 of 706, against 676 for DCG with all its packs. Many of those 706 are one loss spelled several ways, so [the comparison](https://github.com/StartupBros-com/hov-stack/blob/main/tools/hov-guard/compare/README.md) now also counts what is lost.
