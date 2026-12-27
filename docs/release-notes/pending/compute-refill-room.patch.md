## Highlights

- `compute-pool ls` says how much more you can rent on Vast.ai before its automatic refills can't keep up, and a set waits for that room before it buys.

## Details

Vast.ai looks at the credit about every 15 minutes and adds one refill when it is under the threshold. With $10 and $10, refills carry $40 an hour at most. Past that the credit runs out and every rental on the account stops, whoever started it.

`ls` now prints the room left, or a warning when there is none or when the last refill failed. `--json` has the figures under `prepaid`. The room is 90% of what the refills carry plus a day's share of the credit, less what the running and starting machines cost.

`compute-pool up` and `each` buy only machines that fit, and hold back when none does. A stopped machine waits in the same way before it starts again. The set's log says why, and what would change it. Sets on one host count what the others have just asked for. Without automatic refills there is no limit, and Azure sets are not affected. Rentals made with `vastai create instance` aren't held back; its hint now points to `compute-pool ls`.
