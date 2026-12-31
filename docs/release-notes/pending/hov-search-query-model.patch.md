## Highlights

- Changing hov-search's embedding model no longer spoils searches while the new one is being built. Before, they compared numbers from two models.

## Details

With `HOV_EMBED_MODEL` set, a search asked that model even while the stored vectors were still the old one's. It got unrelated sessions for the meaning part and said nothing. A search now always asks the model its vectors came from.
