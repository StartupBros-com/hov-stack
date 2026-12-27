## Highlights

- `compute-pool each NAME units.txt --gpu RTX_5090 --count 24 -- ./search {}` runs a list of commands on rented machines. It tries one machine first, spreads the list, brings every result home and ends the machines.
- `compute-pool up NAME --gpu RTX_5090` rents machines you go on using. An idle one is stopped with its disk kept for a day, and `up` or a new list starts it again.
- `compute-pool run --venue vast` rents one machine for one command.

## Details

Each set has its own process, which carries on when your shell or session ends. `wait NAME` follows it from anywhere, and `down NAME` ends it. A vast machine stops itself when nothing has called it for an hour and it has nothing to do.

`compute-pool sweep --apply` starts the process of a set again after a restart, and leaves that set's machines to it for six hours past their label.

`vastai create instance` now sends its request once. The vendor's own default sends it up to three times, which can rent more than one machine.

`compute-pool prices --cores N` says how many times more a CPU thread on credit costs than a rented one.
