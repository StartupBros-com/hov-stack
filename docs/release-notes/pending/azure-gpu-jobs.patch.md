## Highlights

- `compute-pool run --venue azure` runs a job on an A100 80 GB or a T4 with Azure credit, on accounts that Azure refuses GPU machines. Results are saved while the job runs, so one cut off by its time limit keeps what it had finished.
- Azure credit now shows what is left after use, instead of the amount someone typed in, and a job is refused when the credit left might not cover it along with the jobs already running.

## Details

The job commands are the ones Colab jobs already use, with `--venue azure`. A host switches them on with `gpu_jobs` in its `compute-pool.json`, and the credit reading with `since` on the credit entry: `config/compute-pool.example.json`.
