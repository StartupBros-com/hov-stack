## Highlights

- Outside a project, the agent is now told when a command writes a compressed dump over a day-old one of the same size, and can bring it back. Small ones were only copied.
- A day-old backup that a timer made during a long session no longer counts as the agent's own work. The agent is told when a command writes over it by name.
- Installing a new build of a program over an old one no longer gives a message, unless the new one is less than half as large.

## Details

Except where it says otherwise, this is about files outside a project that are at least a day old, when a command names them as the file it writes.

**Compressed dumps.** `pg_dump shop | gzip > /backups/shop.sql.gz` over yesterday's file left a copy, but the agent was told only if the old file was larger than 5 MB or the new one less than half as large. Now it is also told of a small file that is not text, such as an archive or a picture, unless the new file begins with all of the old one, or the session made the old one itself and it is no backup, such as a picture. Two SQLite files of up to 5 MB are compared in blocks of 4 KB, so a database in which one row changed gives no message. With databases of only a few blocks this can go wrong either way.

Text has not changed: a plain `.sql` dump of up to 5 MB is told of when more than half of its lines are gone, and a larger one unless the new file begins with all of it.

**Backups made during a session.** hov-guard takes what changed since a session's first command for that session's own work and says nothing about it. A session can go on for days, though. A dump, an archive or a database (`.sql`, `.gz`, `.db` and the like) no longer counts as its own once it is a day old, whoever made it.

**Programs.** `cp target/release/app ~/.local/bin/app` over an old program of more than 5 MB gave a message in 0.1.25. Now the copy is kept and nobody is told, also inside a project. If something that is not a program takes its place, such as an error page, or one less than half as large, the agent is told, unless the session put the old program there itself. A download that was cut off after more than half is not noticed.
