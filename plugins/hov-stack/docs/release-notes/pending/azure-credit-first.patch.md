## Highlights

- Agents now spend an Azure credit before cash on processor work that can wait, and know that Azure may refuse A100 jobs.

## Details

The guide used to send all processor work to Vast.ai because it takes fewer dollars there. An Azure credit expires and a Vast.ai rental is cash, so work that fits 64-thread machines and is not urgent now goes to `--venue azure` while the credit lasts.
