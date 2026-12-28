## Highlights

- `compute-pool ls` now says to look again before you end a machine it calls idle.

## Details

One look lasts a few seconds, so a program between two batches read as idle. The renting guide also says what to do with a program that runs for a set time: more threads do not finish it sooner, so run several pieces side by side.
