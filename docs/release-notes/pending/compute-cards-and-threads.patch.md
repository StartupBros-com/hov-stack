## Highlights

- `compute-pool prices --gpu CARD --cores N` finds one machine for a GPU job and a CPU job, and says what it costs against renting the two apart.

## Details

`--gpu` and `--cores` used to exclude each other, so a machine that suits both kinds of work could not be found. Together they list the best Vast.ai offer for each number of cards that also has the threads. Each on-demand offer says how much less or more it costs than the same cards and threads in two rentals. `prices --cores` now names the cards that come with each machine.

`compute-pool ls` reaches a machine over Vast.ai's relay when the machine's own port doesn't answer. Before, such a machine could read as idle while it worked.
