## Highlights

- An old backup outside any project that a command writes over is now copied first, up to 500 MB. Until now the limit was 5 MB, and many database dumps are larger.
- When a script started in another folder deletes a project with work that is nowhere else, the agent is now told right away and gets the line that brings it back.
- If one script takes many projects at once, the agent gets one short message. In our test, one line brought back all 30, each with a commit that was never pushed.

## Details

**Larger backups.** A file outside any project that nobody has touched for a day is copied before a command writes over it, as in `pg_dump … | gzip > /backups/shop.sql.gz` or `tar czf` over an old archive. The limit is now 500 MB for all such files in one folder together. Copying 480 MB took 0.6 to 0.8 seconds in our tests, on a fast disk. If a copy would take longer than 4 seconds, hov-guard leaves it and the command runs. A large file that is only deleted is not copied, since who does that usually wants the space. You are not told when the new file begins with all of the old one, or when the old file is just what the same command left there the last time, as with a dump made every day.

**Projects that vanish.** hov-guard sees the folder a command starts in and the names in it. A script such as `python3 clean.py` can delete a project somewhere else, and neither shows it. The copies were kept, but the agent heard of it only when it next named that project. Now hov-guard remembers which projects a session worked in and looks after each command that can change files whether one is gone. If it held work that is nowhere else, the agent is told. When several agents of one session were at work, each of them is told, because nobody can say which command it was.

What went while no command of the session was running, for example when you delete a project yourself or another chat closes its worktree, comes up only if a later command names it. The copies are there for two weeks all the same.

**Many at once.** Claude Code shows an agent only the start of a very long message. When there is more to say than that, hov-guard now writes one script with every way back and names it in a short message. The script shows those that could put an old file over newer work or bring back what was meant to go, but does not run them. It can still bring back a project that another chat deleted on purpose, so the message says to read it first.

**Careful wording.** When no command names what is gone, the message now says that somebody may have done it on purpose, so that an agent does not put back what you or another chat removed.
