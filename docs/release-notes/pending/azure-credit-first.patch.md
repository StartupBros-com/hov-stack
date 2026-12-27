## Highlights

- A set of machines on Azure's credit now stops before the credit is spent, so it no longer runs on at your card's cost.

## Details

`compute-pool each` and `up` with `--venue azure` follow the rule `compute-pool run` already had: they count what is left of the credit, less what everything running there may still use, and keep 5% back. At that point nothing more is bought or handed out, what runs is let finish, and an `each` set ends its machines and says how to run the rest on Vast.ai.

`compute-pool prices --cores` now says that Azure's credit goes before cash for work that can wait. `"cards"` under `gpu_jobs` in the venue file names the GPUs Azure lets you have, so `prices` stops offering one whose limit is 0.
