## Highlights

- A set of rented machines no longer buys new ones when idle machines are deleted by hand, and it now stops a machine whose graphics card only looks busy.

## Details

`compute-pool up` keeps a set at its size. When its idle machines were deleted with `vastai destroy instance` instead of `compute-pool down`, or a day after they were stopped, the set forgot that nobody needed them and bought replacements: eight machines at $12.90 an hour on 2026-12-30, for a list that was done. It now waits for a new list or `up`, and reads `stopped` when none is left. A machine lost while it was at work is still replaced.

A graphics card's load counts as work only while a program has the card open. NVIDIA's own background service does not count. A killed program can leave memory on a card that then reads 14 or 29% now and then, which kept an idle machine from being stopped.
