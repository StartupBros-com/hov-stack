## Highlights

- A Colab job started with `--checkpoint-id` now saves its work every 15 minutes while it runs. If Colab takes the machine away, the last save is kept.

## Details

A checkpoint was only uploaded when the command ended. On December 29, 2026 Colab took a machine away after 2 hours 18 minutes, and everything was lost.

The job says when its files are good to resume from: `touch "$HOV_CHECKPOINT_OUT/.complete"`. From then on the folder is uploaded every 15 minutes, once nothing in it has changed for ten seconds. When a job ends without its last upload, that save becomes the newest generation of the checkpoint, and the job's reason says so. The next run with the same `--checkpoint-id` starts from it. Jobs without `.complete` behave as before.
