## Highlights

- hov-guard now reads SQL in .sql files and in Python, Node, Ruby or PHP code, and refuses a DROP, a TRUNCATE or a DELETE of every row on a database on a public server.
- When a program wipes a whole project folder, hov-guard now also brings back its branches, its stash and the commits you never pushed.
- We put hov-guard and DCG through 268 commands meant to slip past. Each saved about half. hov-guard stopped 6 of 146 ordinary commands and DCG 55.

## Details

**Databases.** Until now hov-guard read SQL only where the agent typed it. It now also reads a file given to `psql` or `mysql`, and code that the agent writes or runs, when that code opens a database on another machine. An address that it finds in a file counts only for a public server, not for one in your own network. `psql` called by a shell script or a Makefile is still not read. If the address is in an environment file, it looks there: in the file that the command or the code loads, and in `.env` for Prisma, Laravel and Drizzle. It uses such a file only when it is certain which file and which variable count. Otherwise the command runs, so `DATABASE_URL=file:./test.db npx prisma migrate reset` on your own machine is still ordinary work. A refusal names the variable and the file and never shows the address.

Also refused now: a production console told to empty a table, such as `rails runner "User.delete_all"`, `pg_restore --clean` onto a database on another machine, and deleting a Jenkins job, a snapshot of a search server, a Mailgun domain or an Azure pipeline.

**Overwritten files.** A file outside any project is copied first when nobody has touched it for a day, it is no larger than 5 MB and the command names it: `pg_dump … | gzip > /backups/shop.sql.gz`, `cp`, `dd of=`, `tee`. Inside a project you are now also told when several files are moved onto one name, when Git's output is written over an edit (`git show HEAD:app.ts > app.ts`), when a stash is dropped quietly, and when a SQLite database loses most of its rows. We tried 98 ordinary commands, and none got such a message without a loss.

**Commits you never pushed.** `rm` on a project folder is refused, but a script can delete it in ways no guard sees, or put a fresh clone in its place. hov-guard already kept the files Git does not hold. It now also keeps one small pack of what only that folder has: branches, tags, stashes and commits that were never pushed. The agent is told, with the line that brings them back. That line only adds: a branch that has gone on since stays as it is.

You are also told now when a command moves a folder away and then deletes it, as in `mv app /tmp/old && git clone … app && rm -rf /tmp/old`.

**When the check itself fails.** If hov-guard's program crashes or hangs in Claude Code, the command does not run. That now holds for PowerShell too, where Git for Windows is installed. Other agents decide themselves what a hook that hangs means.

**The numbers.** AI agents that had seen neither guard's rules wrote three sets of commands that look like normal work and destroy something. Each command ran in a sealed container, and we counted what was gone. In all, hov-guard saved 132 of 268, each set with a version we froze before reading it, and DCG with its packs 134. The [comparison](https://github.com/StartupBros-com/hov-stack/tree/main/tools/hov-guard/compare) has every set, what still gets past both, and what a copy taken first brings back.
