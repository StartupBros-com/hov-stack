## Highlights

- Preview where a small offline job will run, then use Kaggle’s weekly allowance before spending Colab units.

## Details

- Configure the Kaggle account and CLI in the host's venue file. `status` reads weekly GPU and TPU hours, and `prices --gpu T4` compares them separately from subscription units and cash.
- `--venue included` picks once per job key and never rents a machine. Kaggle keeps the code, inputs and results in a private notebook. Existing commands keep their destinations.
