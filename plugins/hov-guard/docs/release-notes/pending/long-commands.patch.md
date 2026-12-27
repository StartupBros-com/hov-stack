## Highlights

- A folder deleted at the end of a long command is saved, also when it is in another project. Before, only the first 400 words of a command counted.
- A command that names many projects and then deletes in one more has that one saved too.
- An agent is no longer told that it undid somebody else's work when the lines were its own and a helper was running the same file.
- Several agents in one project on a busy machine wait less for each other, so fewer of their changes go unsaved.

## Details

Agents often bring a whole script along in one command. Of 15,011 commands that we had saved, 2,447 were longer than what the guard read to find out which projects to look after. About one in a hundred names a project that it did not look at before, and half of those delete something. Refusals were not affected: a home delete at the end of a command of 900 KB was refused before, and still is.

The guard now reads up to 5,000 different words, and the folders in which a command deletes have places of their own next to the first four projects that it names.
