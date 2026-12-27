## Highlights

- Agents now know how to find one rental for a GPU job and a CPU job, and how to reach a machine whose own ssh port is dead.

## Details

The guide points to `compute-pool prices --gpu CARD --cores N`, which lists Vast.ai machines with both and says what they cost against renting the two apart. When `vast-ssh` times out on a running machine, it gives the route through Vast.ai's relay. It also says when a bid on a CPU machine pays: for batches of a few minutes, at a floor well under the ordinary price.
