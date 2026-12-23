## Highlights

- git-guard sees a git command inside a `case` arm or a function body written on one line.

## Upgrade

Nothing to do. `./setup --update` rebuilds the hooks.

## Details

- `case x in x) git reset --hard ;; esac` and `f() { git push --force; }; f` used to pass. Every git-guard rule now applies there, and the overrides are read in the same places.
- Where a `cd` stands in such a command, the folder of that first git command is not known, so the rules about the current branch stay quiet for it. The rules about lost work still apply.
- Still not seen: git inside `$( )`, in a quoted script such as `sh -c "..."`, or started by `xargs` or `find -exec`.
