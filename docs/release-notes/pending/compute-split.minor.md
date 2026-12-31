## Highlights

- For repeatable CPU searches, compute-pool split runs several at once only if two trials show at least a quarter less time per verified result.

## Details

Run it on a machine you already have, or add `--split N --check ./verify` to `compute-pool each` with a list of batch files in the kit. The solver uses `OMP_NUM_THREADS` and a separate output folder per attempt. Your checker scores each answer. `report.json` keeps the best answer per case and includes the trial time in the total. Existing commands keep their settings.
