## Highlights

- Stopping a round no longer leaves a worker running, or a program that worker had just started.
- A launcher that is missing or not executable no longer uses up the round. The round stays open, and the message says why.
- Checking a round's status, or one damaged line in the try log, no longer keeps a round from starting.

## Details

`round.py`:

- A worker's process starts its agent only once the run has written down which process it is. A run that is stopped or killed before that leaves no agent behind for the next run to start again.
- A stop, and a worker's time limit, halt the worker's processes before they are signalled, so none of them starts another in between. A second stop signal no longer cuts the first one short, a run whose output nobody reads can be stopped, and a stop also ends what a time limit has asked to end and is still waiting for. A program whose parent had already ended is still not found.
- When `timeout`, or the `env` in a script's first line, says it cannot run the launcher's command, and nothing was printed, recorded or noted, the worker did not run. It is reported as failed, `status` shows the reason, and the same command with the launcher put right runs it. Any other worker that ends with status 126 or 127 has had its run, as before. That includes a launcher that runs but does not find the agent, such as a shell script, `nice` or `nohup`.
- A run that meets a `status` call waits for it, up to 10 seconds. A run that meets another run is still refused at once.
- A worker is handed only copies a line names under `tries/`. A line that names any other file no longer takes a place among them.

`record.py`:

- A line counts as a try only if its id, scorer and kept file are text, and its line name is text when it has one. Other lines are counted as lines `try` did not write, so a candidate named only by such a line can be tried again.
- A line nested too deep to read is skipped, and a score too large to compare counts as no score. Either one stopped `tries` and every round.
- `tries` prints a name that the terminal's encoding cannot hold in escaped form.
- `tries --top` refuses a negative number with exit status 2.
- The lock files that `try` and `round.py` leave in a plain folder are no longer committed when that folder, or one it is in, becomes a record. A record that already holds them keeps them. They are safe to delete when no try or round is running.
