## Highlights

- `compute-pool ls` says how much more you can rent on Vast.ai before its automatic refills can't keep up, and a set waits for that room before it buys.

## Details

Vast.ai looks at the credit about every 15 minutes and adds one refill when it is under the threshold. With $10 and $10, refills carry $40 an hour at most. Past that the credit runs out and every rental on the account stops, whoever started it.

`ls` now prints the room left, or a warning when there is none. `--json` has it under `prepaid`. `compute-pool up` and `each` hold back a purchase that wouldn't fit, say why in the set's log, and buy when other rentals end or the refill is raised. Rentals made with `vastai create instance` aren't held back; its hint now points to `compute-pool ls`.
