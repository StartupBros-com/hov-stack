## Highlights

- `compute-pool sweep` can stop an AWS machine that ran past its own end time. It never deletes one.

## Details

Set `"stop_expired": true` on the AWS entry of the venue file. `compute-pool sweep --apply` then stops a running machine whose end has passed, after the same grace and second look as other rentals; its disks stay and go on billing. `compute-pool label aws ID --owner NAME --ttl 3h` sets or moves the end, and `compute-pool stamp --venue aws` prints the tags for a new machine. A machine whose end is more than a day off is marked in `ls`, and with `--tell-idle` its chat hears of it once. Without the setting AWS stays read only.

`compute-pool sweep --tell-idle` no longer exits 1 when no chat can hear about an idle machine; it says so and goes on.
