## Highlights

- `compute-pool ls` can list your AWS machines, disks and snapshots with what they cost, and `--days` adds the AWS bill.

## Details

Give the AWS entry in the venue file `"list_adapter": "aws"` and a `tool` such as `aws --profile your-agent-profile`. Each running machine shows its hourly price and its average CPU over the last hour, so one that is too big stands out. `regions` narrows the read; without it every region is read. compute-pool only reads AWS: `label` refuses and `sweep` never ends anything there.
