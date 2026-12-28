## Highlights

- A set of machines on Azure's credit now spreads to the dearer regions too, instead of waiting for the cheapest one.

## Details

`compute-pool each` and `up` pay at most 1.5 times the first machine's price for the next one. On Azure the cheapest region costs about a third less than the others, and it lets you have one 64-thread machine: a set that asked for four ran on one for eight hours. With `--venue azure` the limit is now twice the first price. `--max-price` still sets your own.
