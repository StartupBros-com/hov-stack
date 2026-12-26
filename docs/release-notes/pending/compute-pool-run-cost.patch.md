## Highlights

- `compute-pool prices --gpu H100 --duration 2h --download-gb 50` compares estimates for the run, including a Vast download. It shows how much work a bid needs to save per hour to beat on-demand.
- `compute-pool ls --days 3` shows recent Vast and Azure charges by campaign, including Azure model calls and rentals that have ended.

## Details

`ls` separates current machine rates from estimated cost to expiry. For a group of like Vast rentals it compares the whole group with its cheapest half. Stopped Vast machines no longer count at the running rate. Their disks can still cost money.

The new options are read-only. They do not change how jobs start, renew or stop.
