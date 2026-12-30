## Highlights

- The rental clean-up can stop an AWS machine that ran past its own end time. It never deletes one.

## Details

Set `"stop_expired": true` on the AWS entry of the venue file. `compute-pool sweep --apply` then stops a running machine whose end has passed, after the same grace and second look as other rentals; its disks stay and go on billing. `compute-pool label aws ID --owner NAME --ttl 3h` sets or moves the end, and `compute-pool stamp --venue aws` prints the tags for a new machine. Machines that would lose something are left alone: those in an Auto Scaling group, and types with disks of their own, which AWS wipes at a stop. AWS itself refuses to stop one-time Spot machines and those with stop protection. The sweep reports each of these once a day until you end it. A machine whose end is more than a day off is marked in `ls`, and with `--tell-idle` its chat hears of it once. Without the setting AWS stays read only.

`compute-pool sweep --tell-idle` no longer exits 1 when no chat can hear about an idle machine; it says so and goes on. It does exit 1, once a day, while no message can be sent at all.
