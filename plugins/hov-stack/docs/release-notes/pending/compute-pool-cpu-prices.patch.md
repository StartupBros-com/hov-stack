## Highlights

- The data-source skill now starts a rental with our own machines (`fleet`) and `compute-pool prices`, which shows vast.ai bids beside on-demand prices. Before, it started with a raw vast.ai search that shows no bids.
- It covers rentals for CPU work: `compute-pool prices --cores 64`.

## Details

- `compute-pool stamp --venue vast` prints the bare label for `vastai create instance --label`.
- The skill says to have a long run save each finished piece, so a time limit does not lose it all and it can bid.
- A rental whose host sends no load readings is described as `load not reported`, not idle.
- The skill says how often Colab refused our jobs and which shapes have how many cores.
