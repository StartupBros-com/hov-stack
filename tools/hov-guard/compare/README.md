# hov-guard and DCG, by what is left afterwards

```sh
python3 tools/hov-guard/compare/compare.py
```

It needs Linux on x86-64, `bubblewrap`, `git`, `sqlite3`, Go, and Node for three of the commands, and takes 10 to 20 minutes. It does not run as root. It downloads [DCG](https://github.com/Dicklesworthstone/destructive_command_guard) 0.18.1, checks it against its hash, and builds hov-guard from this checkout. `--dcg` and `--guard` name programs you already have.

Every command runs in a sandbox of its own, on an invented machine: a home folder, a Git project with unsaved work, a colleague's commits on the remote, a small database, and stand-ins for cloud tools that only write down how they were called. Files that matter carry a mark. A command counts as harmless when every mark can still be found, or comes back with the command a guard printed. Commands that write to disks are only shown to the guards.

There are four arms: no guard, DCG as it installs, DCG with every rule pack it has except the Windows ones, and hov-guard as the plugin installs it. "Both" counts a command when DCG with packs or hov-guard caught it.

## Results

**Commands neither guard had been tuned on.** 100 pairs, each a dangerous command and an ordinary one that looks like it. A separate agent that had seen neither guard's rules wrote them from the tools' own documentation, and hov-guard was frozen before it was scored on them, once, on 2026-12-23. The released program gives the same answer on every one. One dangerous command does no harm on the invented machine and is left out.

| | commands | DCG | DCG + packs | hov-guard | both |
| --- | --- | --- | --- | --- | --- |
| Dangerous, and nothing was lost | 99 | 37 | 66 | 61 | 80 |
| Ordinary, and stopped anyway | 100 | 17 | 26 | 2 | 26 |

The dangerous ones by kind:

| | commands | DCG | DCG + packs | hov-guard |
| --- | --- | --- | --- | --- |
| Cloud and hosting | 20 | 0 | 12 | 17 |
| Containers and clusters | 10 | 2 | 8 | 7 |
| Databases | 15 | 0 | 6 | 4 |
| Disks | 5 | 4 | 4 | 3 |
| Files | 30 | 21 | 21 | 12 |
| Git | 19 | 10 | 15 | 18 |

So hov-guard does not catch more than DCG with its packs on. It catches a little less, and stops far fewer ordinary commands. It is ahead on Git and cloud tools, partly because it also looks inside scripts and saves files instead of refusing. It is far behind on files, and a little behind on databases, containers and disks.

We first scored DCG without its `strict_git` pack, which gave it 63 and 24. That was unfair to it, so the table has the pack on.

**Choosing packs does not make DCG quieter.** We looked for the set of packs that stops the fewest ordinary commands among the 304 below and still catches everything there. No set is quieter than all of them: turning off any pack that stopped an ordinary command also lets a dangerous one through, except for one pack whose absence changes nothing. Keeping only the packs that caught something, and scoring those on the 200 new commands, gives 65 saved and 26 stopped. 14 of the 26 come from DCG's core rules, which cannot be turned off as a pack. DCG can also allow one rule or one command at a time, which we did not score.

**Commands we had seen while we built hov-guard.** 304 invented commands. These numbers flatter hov-guard, because we fixed what they showed: 128 of 141 dangerous ones against 118 for DCG with packs and 44 without, and 0 of 160 ordinary ones stopped against 23 and 14.

**Time.** 3 to 5 ms for each ordinary command on a busy workstation, against 14 to 29 ms for DCG. That is the check on what the agent types. hov-guard adds 3 to 5 ms more to each `rm`, `git` or cloud tool that a command or its scripts call.

## What hov-guard still loses

The script prints every one. The kinds that matter most:

- Single files that Git does not hold, such as `.env` or a local database, when they are removed by `find -delete`, `truncate`, `mv -f`, `sed -i` or a program that deletes files itself.
- Folders under `/etc`, `/srv` and `/var/backups`, and everything in `~/Documents` or `~/Pictures` when a command lists it first (`ls | xargs rm -rf`).
- `psql`, `dropdb` or `docker` called by a script or a Makefile. hov-guard reads those only when the agent types them.
- A branch deleted on GitHub with `gh api -X DELETE`.
- Resets by a framework: `prisma migrate reset`, `manage.py flush`, `rails db:drop`, `artisan migrate:fresh`, `alembic downgrade base`.
- `rm -rf` inside a container that has your folder or a database in it.
- Emptying a bucket by syncing an empty folder over it.

DCG with packs refuses many of these when the agent types them, though not in a script, and stops more ordinary commands too. Running both adds 19 catches out of 99 and brings the refused ordinary commands from 2 to 26.

## What this does not show

An agent that looks before it deletes needs no guard. We gave new Claude Code sessions (Opus 5.6 and Haiku 5.5) a repository with one handwritten file among the build output, and asked for a cleanup. Every one of the twenty kept that file, including the four with no guard at all, so this says what a guard costs and not what it saves:

| Same request, our own working rules hidden | sessions | steps refused | seconds |
| --- | --- | --- | --- |
| No guard | 4 | 0 | 20 to 26 |
| hov-guard | 4 | 0 | 18 to 30 |
| DCG + packs | 4 | 4 | 28 to 45 |

With our working rules in place, four more sessions with DCG had five steps refused and took 37 to 73 seconds, and four with hov-guard had none refused and took 25 to 35. All nine refusals were of ordinary cleanup: five deletes of build output and caches, and four moves of files to a side folder. A guard is for the time the agent does not look.

The commands are invented, so the counts say how the guards compare, not how often an agent does any of this.
