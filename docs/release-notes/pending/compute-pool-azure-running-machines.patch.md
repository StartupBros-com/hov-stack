## Highlights

- compute-pool now shows what your Azure machines cost an hour and when the credit runs out. It counts them before it starts a GPU job.

## Details

Nothing at Azure stops when a credit runs out: the card pays. `compute-pool status` and `prices` now take what running machines and jobs may still use off the credit, and say how long the credit lasts at the machines' hourly rate. `compute-pool run --venue azure` counts the machines too; before, it counted only other GPU jobs. On 2026-12-25 fifteen machines used $41 an hour, more than three times what the jobs did.

`compute-pool ls` also reads the whole Azure subscription now. It used to miss a machine started outside our labelled resource groups. With 20 groups it takes 12 seconds instead of 132.
