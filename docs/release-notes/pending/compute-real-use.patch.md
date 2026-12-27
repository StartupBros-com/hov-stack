## Highlights

- `compute-pool ls` checks with the machine itself before it calls a rental idle, and shows when other tenants are using threads you pay for.

## Details

Vast.ai reported 0% CPU for three machines whose 208 and 384 threads were all busy. `ls` now asks each machine that Vast.ai calls idle or half used, over ssh for three seconds. If the machine doesn't answer, the row says the reading is Vast.ai's. A machine whose graphics driver is broken reads `GPU not readable`.

A rental of 64 threads or more that gets under three quarters of them while work waits now reads `54 of 128 threads in use, more are waiting`. The end of the listing adds up what the missing threads cost.

An Azure machine that is switched off now says so. It used to look like a running machine without a price.

`--json` adds `load_from`, `cpu_wait`, `crowded` and `ssh_urls`. `vast-ssh` takes a known address from `VAST_SSH_URL` and then doesn't ask Vast.ai for it.
