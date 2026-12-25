## Highlights

- Agents can now run your own AI model on Azure credit: the compute-pool instructions say to put the model server and the script that calls it in one job.

## Details

Agents that needed a model to label data passed over the credit, because nothing said a job could do that. Measured on one Azure A100 on 2026-12-25: a 27B model (31 GB) was downloaded, loaded and answering 7 minutes after the command began, then read about 2,700 prompt tokens a second. The machine had 483 GB of free disk. The same sentence is in `compute-pool run --help`.
