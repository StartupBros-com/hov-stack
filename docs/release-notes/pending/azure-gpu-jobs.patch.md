## Highlights

- The compute-pool command runs jobs on an A100 or T4 with Azure credit, even if Azure refuses you GPU machines. A job cut off by its time limit keeps what it had finished.
- Azure credit now shows what is left after use. A GPU job is refused when that might not cover it, because Azure charges your card for anything past the credit.

## Details

`compute-pool run --venue azure`, then the job commands Colab jobs already use, with `--venue azure`. A host switches them on with `gpu_jobs` in its `compute-pool.json`, and the credit reading with `since` on the credit entry: `config/compute-pool.example.json`.
