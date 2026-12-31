## Highlights

- For CPU searches, compute-pool split finishes the batch in parallel only if time per verified result falls by at least 25% in both trials and overall.

## Details

Run it on a machine you already have, or add `--split N --check ./verify` to `compute-pool each` with a list of batch files in the kit. The solver uses `OMP_NUM_THREADS` and a separate output folder per attempt. Your checker scores each answer. `report.json` keeps the best answer per case and includes the trial time in the total. Existing commands keep their settings.
