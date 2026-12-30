## Highlights

- The rental clean-up can delete an AWS disk snapshot that is past its own end, and AWS keeps it for at least a week in case you still need it.

## Details

Set `"delete_expired_snapshots": true` beside `"stop_expired": true` on the AWS entry of the venue file. `compute-pool sweep --apply` then deletes a snapshot whose end has passed, after the grace and a second look. The end comes from its tags: `pool-expires`, or an `expires` date. It deletes only in regions where a Recycle Bin rule keeps every deleted snapshot for 7 days or more. Where there is none, the sweep deletes nothing, exits 1 once a day and prints the command that adds the rule. The sweep also prints the command that restores a deleted snapshot, and with `--tell-idle` sends it to the chat named in the tags. `compute-pool label aws snap-ID --owner NAME --ttl 7d` sets or moves a snapshot's end. Without the setting nothing changes. Machines and disks on AWS are still never deleted.
