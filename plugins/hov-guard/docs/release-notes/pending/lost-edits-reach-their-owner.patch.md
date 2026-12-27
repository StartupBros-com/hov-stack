## Highlights

- When another chat or program overwrites an uncommitted edit, the agent that made the edit is told and can put it back, also when that ran from another project.
- An agent is no longer blamed for work it never touched, because a folder in its command has the same name as one of yours.
- The last edit of an agent's turn is copied at once, so it is safe while it waits for you.
- Files saved for an agent now stay for the two weeks it was promised. On a busy machine they could be gone after two or three days.
- A command no longer waits up to five seconds, and goes without a copy, because old copies are being cleared.

## Details

- Two live agents, one overwriting a file the other had just edited: without the guard the edit was lost in 6 of 6 runs and nobody noticed. With this version it was back in 6 of 6. With 0.1.6 it was back in 3 of 6, only when both worked in the same project. When the overwrite came after the agent had already reported to its user, it heard of it with its next command and put the edit back in 3 of 3 runs.
- A command counts as naming a file only by a path, folder or pattern that leads to it. When nobody can say which command took an edit, no other agent is asked to act on it.
- Copies are brought up to date after every command that can write, not only before the next one. That took 20 to 67 ms more per such command in seven projects on a busy machine.
- Clearing old copies runs in a process of its own. It used to run inside the check before a command, once an hour, and before almost every command once the copies passed 2 GB.
- Copies an agent was told about have 5 GB of their own. The other 2 GB hold copies that can be made again and losses nobody was told of, and the ones that can be made again go first.
- `HOV_GUARD_REMOVE` accepts a folder below your home written in quotes, as in `HOV_GUARD_REMOVE='~/old-site'`, and as the second name in a list.
- When a command is not valid shell, the refusal says on which line and column it breaks.
