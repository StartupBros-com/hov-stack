## Highlights

- Renting a machine now starts with your own free computers, then compares full prices with cheaper bids side by side.
- Price lists now cover processor-only work too, not just GPUs.

## Details

- The skill starts a rental with `fleet` and `compute-pool prices`. Before, it started with a raw vast.ai search that shows no bids.
- `compute-pool prices --cores 64` ranks rentals for CPU work.
- `compute-pool prices --gpu` puts credit you hold above the prices and marks the rows it can pay for.
- `compute-pool stamp --venue vast` prints the bare label for `vastai create instance --label`.
- The skill says to have a long run save each finished piece, so a time limit does not lose it all and it can bid.
- A rental whose host sends no load readings is described as `load not reported`, not idle.
- The skill says how often Colab refused our jobs and which shapes have how many cores.
