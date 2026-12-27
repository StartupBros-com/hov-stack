## Highlights

- `compute-pool ls` shows when a rented many-core machine uses only a few of its threads, and what the rest costs.

## Details

A machine of 64 threads or more with an idle GPU and under a quarter of its threads working used to read `busy`. The row now says `26 of 208 threads in use, GPU 0%`, and the end of the listing adds up the dollars.

Vast.ai sends no load readings for some hosts. `ls` now asks those machines itself, over ssh for three seconds, instead of telling you to.

`--json` adds `threads_in_use` and `underused`.
