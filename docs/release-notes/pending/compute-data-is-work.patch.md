## Highlights

- `compute-pool ls` no longer calls a rented machine idle while data moves to or from it.

## Details

On December 29, 2026 two rentals looked idle within ten minutes: one while a chat uploaded to it, one while it fetched a model at 128 MB/s. The look inside a machine now also reads its network counters, and 0.2 MB/s or more counts as work. Seven quiet or computing machines read 0.02 MB/s or less that day. `ls --json` gives the reading as `net_mb_s`, and `sweep --tell-idle` uses the same rule.
