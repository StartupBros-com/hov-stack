## Highlights

- Free monthly credit at Modal now shows up beside rental prices, so agents use it before spending money.
- Credit that cannot buy a graphics card yet can still pay for processor-only work, and the price list says how many hours it covers.

## Details

- The skill covers Modal: a named, detached run, its time limit, and saving finished pieces to a volume.
- `compute-pool` reads Modal: credit left this month, prices, running apps, and `sweep` for apps past their expiry.
- `compute-pool prices --cores 64` lists what unspent Azure and Modal credit covers, in hours, above the rentals.
- A venue marked `cpu_only` is left out of GPU prices, with what is missing named.
- `vastai search offers` prints one line on stderr naming `compute-pool prices`.
