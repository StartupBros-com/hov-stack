## Highlights

- Run a small, offline job against Kaggle's weekly allowance before using Colab subscription units. Preview the choice with `compute-pool run --venue included --plan --accelerator T4 -- COMMAND`.

## Details

- Configure the Kaggle account and CLI in the host's venue file. `status` reads weekly GPU and TPU hours, and `prices --gpu T4` compares them separately from subscription units and cash.
- `--venue included` picks once per job key and never rents a machine. Kaggle keeps the code, inputs and results in a private notebook. Existing commands keep their destinations.
