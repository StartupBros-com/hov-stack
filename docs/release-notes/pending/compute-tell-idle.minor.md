## Highlights

- Let the chat that rented a machine hear about it when the machine sits idle.

## Details

`compute-pool sweep --apply --tell-idle` sends one message through `hov` to the chat that rented a vast machine, when the machine did nothing at two sweeps in a row. It ends nothing. It also records what each machine used, and `compute-pool ls --days 3` then says which share of each campaign's money went to work. Without the option nothing changes.
