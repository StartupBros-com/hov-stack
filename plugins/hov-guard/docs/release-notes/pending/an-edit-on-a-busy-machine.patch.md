## Highlights

- Several agents in one project on a busy machine: an uncommitted edit that is written over is saved. In a test under heavy load, 16 of 36 were lost before and 0 of 72 now.
- The agent whose edit it was was told in all 72 cases, and an edit no longer waits up to 2 seconds for its turn.
- After one slow moment, new files are saved again after 15 seconds. It took ten minutes before.
- An agent that deletes a whole project by its path is told that its own command did it.

## Details

After each command the guard compares your files with its copies, asks Git what is not committed, and brings the copies up to date. Git takes a second or more on an overloaded machine. When another program put a file back in that second, the copy was dropped without a comparison. The files are now compared once more after Git has answered.

We tried it with one agent that edits, one program that puts the old text back at once, and three more agents that run commands, all in one project and with 7 to 25 percent of one processor core. All 72 edits were saved and reported.
