## Highlights

- `compute-pool` now picks GPUs by what a finished piece should cost, not by the lowest price an hour. Say `--gpu-mem 24` and it chooses among every current card with that much memory.
- `compute-pool prices --gpu CARD` ends with the cards that should do the same work for less.
- A set now writes to your chat before costly work is stopped at its time limit. Type the command again with a longer `--timeout` and the running pieces get it.

## Details

A card is rated from the memory speed and deep learning score that vast lists for it, and the pieces a set times correct the rating. A faster card may cost more an hour than the usual ceiling allows, and the set's log says why one was bought. `run --venue vast --gpu-mem 24G` works without naming a card. The ratings come from eleven kinds of card timed on language-model work; a ratio of two cards can be off by a quarter, so time a piece before you rent many.
