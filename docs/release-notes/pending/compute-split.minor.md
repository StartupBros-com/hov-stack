## Highlights

- `compute-pool split` tries running several CPU searches at once and checks whether they produce more useful work for the money. It finishes the batch with the split only if it saves at least a quarter in both trials and overall.

## Details

Run it on a machine you already have, or add `--split N --check ./verify` to `compute-pool each` with a list of batch files in the kit. The solver uses `OMP_NUM_THREADS` and a separate output folder per attempt. Your checker scores each answer. `report.json` keeps the best answer per case and includes the trial time in the total. Existing commands keep their settings.
